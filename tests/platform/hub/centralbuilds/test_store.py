"""U-HUB-centralbuilds (ADR-538 section 4c points 2 and 3): the build loop at the hub with a real PostgreSQL
(`agent_hub.centralbuilds.store`) - the rules and the executor's archive channel come through the seams
(`agent_hub.centralbuilds.seams`, read from the stored records in `test_seams.py`), which these tests drive directly.

A test that needs records of the kinds `registry_token` and `github_app` writes them in a transaction of its own, which
it rolls back."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.centralbuilds import jobs, loop, seams, store
from agent_hub.device.features import record_features
from agent_hub.errors import HubError
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate, Capacity, Load
from tests.platform.hub.central.test_central import certificate, features, post, root_public
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

RULE_ID = "01a27e33-0000-7000-8000-0000000000e1"
TASK_ID = "01a27e33-0000-7000-8000-0000000000e2"
WG_ID = "01a27e33-0000-7000-8000-0000000000e3"
HEAD, NEWER = "a" * 40, "b" * 40
CHANNEL = "https://executor.test:8443"
RULE = {
    "task": TASK_ID,
    "repo": "example-org/api",
    "branch": "develop",
    "app": "example-builds",
    "registry": "registry-1.docker.io",
    "image": "example-org/api",
    "tag": "beta",
    "cpus": 4,
    "timeout_seconds": 3600,
    "max_bytes": 8 * 1024**3,
}
ONLINE_SECONDS = 90


def item(version: int = 1, *, removed: bool = False, rule_id: str = RULE_ID, label: str = "api-beta") -> dict[str, Any]:
    return {
        "created_at": "2026-12-16T10:00:00.000Z",
        "id": rule_id,
        "label": label,
        "removed": removed,
        "rule": None if removed else RULE,
        "version": version,
        "sig": "A" * 86,
    }


@pytest.fixture
def executor(desk: Desk) -> Actor:
    found: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, found))
    features(desk, found, store.FEATURE)
    online(desk, found)
    return found


def _builder(desk: Desk) -> Actor:
    """An online platform device that builds, of the class M6 (a device without a class gets no VM, ADR-1085 D16)."""
    found: Actor = desk.fleet.platform_device()[0]
    features(desk, found, store.DEVICE_FEATURE)
    desk.fleet.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", found.id)
    online(desk, found)
    return found


@pytest.fixture
def runner(desk: Desk) -> Actor:
    return _builder(desk)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, executor: Actor) -> list[dict[str, Any]]:
    """The two seams wired: the rules a test puts in the list, and the executor's channel."""
    rules: list[dict[str, Any]] = [item()]
    monkeypatch.setattr(seams, "rules", lambda connection: list(rules))
    monkeypatch.setattr(seams, "channel", lambda connection, device: CHANNEL if str(device) == executor.id else None)
    return rules


@pytest.fixture
def records(migrated_db: HubDatabase) -> Any:
    """`records(executor, *kinds)`: a transaction of the database's superuser in which the executor holds the records
    `kinds` (rolled back at its end, module docstring)."""
    return lambda executor, *kinds: _records(migrated_db, executor, *kinds)


@contextmanager
def _records(database: HubDatabase, executor: Actor, *kinds: tuple[str, str]) -> Iterator[psycopg.Connection[Any]]:
    with database.admin(autocommit=False) as connection:
        for number, (kind, name) in enumerate(kinds):
            connection.execute(
                "INSERT INTO hub.central_secret"
                " (id, version, device_id, kind, name, created_at, sealed, sig, stored_at)"
                " VALUES (%s, 1, %s, %s, %s, now(), %s, %s, now())",
                (f"01a27e33-0000-7000-8000-00000000c{number:03d}", executor.id, kind, name, b"x" * 64, b"s" * 64),
            )
        try:
            yield connection
        finally:
            connection.rollback()


BOTH = (("registry_token", "registry-1.docker.io"), ("github_app", "example-builds"))
ORG_ID = "01a27e33-0000-7000-8000-0000000000e4"
SESSION_ID, OLDER_SESSION = "01a27e33-0000-7000-8000-0000000000e5", "01a27e33-0000-7000-8000-0000000000e6"


def _fixed_task(connection: psycopg.Connection[Any], *, sessions: bool = True) -> None:
    """The rule's fixed task (`TASK_ID`) of organization `ORG_ID` and workgroup `WG_ID`, with an older and a newer main
    session and a subagent session, which `store.with_owners` must not name."""
    connection.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', now(), now(), now())",
        (TASK_ID, ORG_ID, WG_ID, WG_ID),
    )
    if not sessions:
        return
    for session, parent, depth, ago in (
        (OLDER_SESSION, None, 0, 60),
        (SESSION_ID, None, 0, 30),
        ("01a27e33-0000-7000-8000-0000000000e7", SESSION_ID, 1, 0),
    ):
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
            " state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, 'stopped', now() - make_interval(secs => %s))",
            (session, TASK_ID, ORG_ID, WG_ID, WG_ID, parent, depth, ago),
        )


def test_an_order_whose_fixed_task_has_no_main_session_or_is_gone_is_left_out(executor: Actor, records: Any) -> None:
    """Nobody would bear such a build: the device gets no order of it (`store.with_owners`)."""
    with records(executor) as connection:
        _fixed_task(connection, sessions=False)
        orders = [{"task_id": TASK_ID, "build_id": "b1"}, {"task_id": "01a27e33-0000-7000-8000-0000000000e9"}]
        assert store.with_owners(connection, orders) == []
        assert store.with_owners(connection, []) == []


def _decide(desk: Desk, connection: psycopg.Connection[Any], heads: dict[str, store.Read]) -> store.Changes:
    return store.decide(connection, root_public(), heads, desk.hub.clock(), ONLINE_SECONDS)


def _rows(connection: psycopg.Connection[Any]) -> list[tuple[str, str | None, int]]:
    found = connection.execute("SELECT state, reason, seq FROM hub.central_build ORDER BY n").fetchall()
    return [(row[0], row[1], row[2]) for row in found]


def test_no_rule_reads_and_orders_nothing(desk: Desk, executor: Actor) -> None:
    """Without a stored rule and a reported channel the seams give none: nothing is read, nothing ordered."""
    with desk.hub.pool.connection() as connection:
        assert store.to_read(connection) == []
        assert store.serving(connection, root_public(), desk.hub.clock(), ONLINE_SECONDS) == []
        assert seams.items(connection, [(RULE_ID, 1)]) == {}
        assert seams.channel(connection, UUID(executor.id)) is None
        assert store.executor_orders(connection, UUID(executor.id)) == []


def test_a_head_is_judged_by_the_executor_that_holds_the_records(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    with records(executor, *BOTH) as connection:
        changes = _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert _rows(connection) == [("waiting", None, 1), ("judge", None, 2)]
        assert changes.rows == 2
        assert changes.told == {executor.id}
        [order] = store.executor_orders(connection, UUID(executor.id))
        assert (order["head"], order["step"], order["attempt"], order["rule"]["label"]) == (
            HEAD,
            "judge",
            0,
            "api-beta",
        )
        # the same head again changes nothing; the read is recorded once
        assert _decide(desk, connection, {RULE_ID: store.Read(HEAD)}).rows == 0
        reads = connection.execute("SELECT head, failure FROM hub.central_build_read").fetchall()
        assert [tuple(row) for row in reads] == [(HEAD, None)]


def test_without_both_records_no_executor_takes_the_build(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    with records(executor, BOTH[0]) as connection:
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert _rows(connection) == [("waiting", None, 1)]
        assert not store.holds(connection, UUID(executor.id), "registry-1.docker.io", "example-builds")


EXTERNAL_RULE = {
    **{key: value for key, value in RULE.items() if key != "tag"},
    "kind": "external",
    "path": "images/lnurl",
    "sources": ["https://github.com/example-vendor/example-sdk.git"],
    "fail_on": "critical",
    "credentials": {
        "source": "socket",
        "app_id": 7,
        "token_host": "auth.docker.io",
        "registry_token": "REGISTRY_TOKEN",
        "registry_username": "REGISTRY_USERNAME",
        "signing_key": "IMAGE_SIGNING_KEY",
        "app_key": "BUILD_APP_KEY",
    },
}


def test_an_external_rule_needs_no_record_only_an_executor_with_the_socket(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """Amendment of #1632: an external rule's executor is chosen by `central.builds.socket` alone, never by a central
    record; without such an executor the build waits and shows why, once."""
    wired[0] = {**item(), "rule": EXTERNAL_RULE}
    with records(executor) as connection:  # no central secret at all
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert _rows(connection) == [("waiting", None, 1), ("waiting", store.NO_SOCKET_EXECUTOR, 2)]
        assert _decide(desk, connection, {RULE_ID: store.Read(HEAD)}).rows == 0  # shown once, not again each pass
        assert _rows(connection)[-1] == ("waiting", store.NO_SOCKET_EXECUTOR, 2)
        audit = connection.execute(
            "SELECT detail->>'reason' FROM hub.audit WHERE action = %s ORDER BY seq DESC LIMIT 1", (store.AUDIT,)
        ).fetchone()
        assert audit is not None
        assert audit[0] == store.NO_SOCKET_EXECUTOR
        record_features(connection, executor.id, [store.FEATURE, store.SOCKET_FEATURE])
        changes = _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert _rows(connection)[-1] == ("judge", None, 3)
        assert changes.told == {executor.id}
        assert not store.holds(connection, UUID(executor.id), "registry-1.docker.io", "example-builds")


BUILD_OF_VERSION = "01a27e33-0000-7000-8000-00000000b001"


def test_only_a_held_external_version_publishes_a_digest(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """`store._external` (Review 2 at 66451148): the build's own rule version decides; a version the hub does not hold
    is no external rule, so its `published` takes no digest (fails closed)."""

    def build(version: int) -> loop.Build:
        return loop.Build(BUILD_OF_VERSION, RULE_ID, version, "api-beta", "example-org/api", HEAD, loop.PUBLISH)

    with records(executor) as connection:
        assert not store._external(connection, build(1))  # a branch rule
        wired[0] = {**item(), "rule": EXTERNAL_RULE}
        assert store._external(connection, build(1))
        assert not store._external(connection, build(2))  # the hub holds no version 2: neither newest nor stored
        wired[:] = []
        assert not store._external(connection, build(1))  # the rule is gone: no version at all


def test_a_branch_rule_still_needs_its_records_and_ignores_the_socket(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    with records(executor) as connection:
        record_features(connection, executor.id, [store.FEATURE, store.SOCKET_FEATURE])
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert _rows(connection) == [("waiting", None, 1)]  # no record, no executor, and no socket reason either


def test_a_failed_read_is_shown_once_until_it_changes(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    with records(executor, *BOTH) as connection:
        reset = 1797440400.0  # 2026-12-16T17:00:00Z
        for remaining in (4999, 4998):  # the quota alone makes no new record
            failed = store.Read(None, store.NOT_FOUND, "Branch not found", 404, remaining, 5000, reset)
            _decide(desk, connection, {RULE_ID: failed})
        _decide(desk, connection, {})  # a rule the pass did not read
        _decide(desk, connection, {RULE_ID: store.Read(None, store.NOT_FOUND, "Branch not found")})  # no status
        reads = connection.execute(
            "SELECT head, failure, failure_text, status, quota_remaining, quota_limit, quota_reset"
            " FROM hub.central_build_read ORDER BY id"
        ).fetchall()
        at = datetime.fromtimestamp(reset, UTC)
        assert [tuple(row) for row in reads] == [
            (None, "not_found", "Branch not found", 404, 4999, 5000, at),
            (None, "not_found", "Branch not found", None, None, None, None),
        ]
        assert _rows(connection) == []
        details = connection.execute(
            "SELECT detail FROM hub.audit WHERE action = 'central_build.read' ORDER BY seq"
        ).fetchall()
        assert details[0][0] == {
            "label": "api-beta",
            "head": None,
            "failure": "not_found",
            "status": 404,
            "remaining": 4999,
            "limit": 5000,
            "reset": "2026-12-16T17:00:00Z",
        }


def _fetched(desk: Desk, connection: psycopg.Connection[Any], executor: Actor) -> str:
    """A build of the rule judged and fetched by the executor, so the loop places it next; its ID."""
    _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
    [build] = [str(order["build_id"]) for order in store.executor_orders(connection, UUID(executor.id))]
    now, me = desk.hub.clock(), UUID(executor.id)
    store.step_report(connection, me, build, step="judge", outcome="build", reason=None, now=now)
    store.step_report(connection, me, build, step="fetch", outcome="fetched", reason=None, now=now)
    return build


def _listing(monkeypatch: pytest.MonkeyPatch, found: list[Candidate]) -> list[tuple[bool, bool, Any]]:
    """`found` (read at each call, so a test may change it in place) as the answer of `load.candidates`, by a stub of
    its signature: `run`, `reserved_now` and `reads` keyword only, as `store.ranked_device` passes `run` and `reads`
    since #2231; the keywords of each call, in order."""
    asked: list[tuple[bool, bool, Any]] = []

    def candidates(
        connection: Any,
        wg_id: UUID | str,
        now: datetime,
        online_seconds: int,
        *,
        run: bool = False,
        reserved_now: bool = True,
        reads: Any = None,
    ) -> list[Candidate]:
        asked.append((run, reserved_now, reads))
        return found

    monkeypatch.setattr(load, "candidates", candidates)
    return asked


def _room(monkeypatch: pytest.MonkeyPatch, runner: Actor) -> None:
    room = Capacity(vm_memory_budget_mib=16384, vm_memory_used_mib=0)
    _listing(monkeypatch, [Candidate(device_id=runner.id, online=True, capacity=room)])


def _last_audit(connection: psycopg.Connection[Any]) -> Any:
    row = connection.execute(
        "SELECT detail FROM hub.audit WHERE action = 'central_build.state' ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_build_whose_fixed_task_has_no_main_session_is_not_placed_and_ends_no_owner(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody would bear its VM: the build ends `error` with `no_owner` instead of being placed on a device that would
    never see its order; a new head is judged again like after every `error`."""
    _room(monkeypatch, runner)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection, sessions=False)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        assert _rows(connection)[-1][:2] == ("error", store.NO_OWNER)
        ended = {"build_id": build, "label": "api-beta", "state": "error", "reason": "no_owner"}
        assert _last_audit(connection) == ended
        assert store.device_orders(connection, UUID(runner.id)) == []
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})  # the same head: not judged again
        assert _rows(connection)[-1][:2] == ("error", store.NO_OWNER)
        _decide(desk, connection, {RULE_ID: store.Read(NEWER)})  # a new head is
        assert _rows(connection)[-1][0] == "judge"


OTHER_TASK = "01a27e33-0000-7000-8000-0000000000e8"
"""A fixed task the hub does not hold: nobody would bear a build of it."""


def _of_task(version: int, task: str) -> dict[str, Any]:
    return {**item(version), "rule": {**RULE, "task": task}}


@pytest.mark.parametrize(
    ("built", "newest", "state"),
    [
        (TASK_ID, OTHER_TASK, "building"),  # the build's own version is payable: placed, whatever the newest names
        (OTHER_TASK, TASK_ID, "error"),  # its own version names nobody: never placed, though the newest has owners
    ],
)
def test_the_owner_of_a_build_is_its_own_rule_versions_task_after_a_re_signed_rule(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
    built: str,
    newest: str,
    state: str,
) -> None:
    """The no-owner check reads the same rule version as the device's order (`_items_of`), so a re-signed rule naming
    another task neither ends a payable build nor places one that nobody bears."""
    _room(monkeypatch, runner)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        wired[:] = [_of_task(1, built)]
        build = _fetched(desk, connection, executor)
        wired[:] = [_of_task(2, newest)]  # re-signed while the build of version 1 waits for its placement
        monkeypatch.setattr(seams, "items", lambda connection, wanted: {key: _of_task(key[1], built) for key in wanted})
        _decide(desk, connection, {})
        assert _rows(connection)[-1][0] == state
        orders = [order["build_id"] for order in store.device_orders(connection, UUID(runner.id))]
        assert orders == ([build] if state == "building" else [])
        if state == "building":  # a placed build whose own version names nobody any more stops at the next pass
            connection.execute("DELETE FROM hub.session WHERE task_id = %s", (TASK_ID,))
            _decide(desk, connection, {})
            assert _rows(connection)[-1][:2] == ("error", store.NO_OWNER)


def test_a_placed_build_whose_fixed_task_lost_its_main_sessions_ends_no_owner(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _room(monkeypatch, runner)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        assert [order["build_id"] for order in store.device_orders(connection, UUID(runner.id))] == [build]
        connection.execute("DELETE FROM hub.session WHERE task_id = %s", (TASK_ID,))
        assert store.device_orders(connection, UUID(runner.id)) == []  # left out until the loop's next pass
        _decide(desk, connection, {})
        assert _rows(connection)[-1][:2] == ("error", store.NO_OWNER)
        assert _last_audit(connection)["reason"] == "no_owner"


@pytest.mark.parametrize("digest", [False, True])
def test_the_steps_the_placement_and_the_reports(
    digest: bool,
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = Capacity(vm_memory_budget_mib=16384, vm_memory_used_mib=0)
    found = [
        Candidate(device_id=runner.id, online=True, capacity=room),
        Candidate(device_id=executor.id, online=True, capacity=room),  # no ci.central_build: never placed on
        Candidate(device_id=runner.id, online=True, capacity=replace(room, vm_memory_budget_mib=4096)),  # no room
    ]
    _listing(monkeypatch, found)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        [build] = [order["build_id"] for order in store.executor_orders(connection, UUID(executor.id))]
        if digest:  # the same rule as an external rule from here on (same version): only its image names a digest
            wired[0] = {**item(), "rule": EXTERNAL_RULE}
        now, me = desk.hub.clock(), UUID(executor.id)
        with pytest.raises(HubError):
            store.step_report(connection, UUID(runner.id), build, step="judge", outcome="build", reason=None, now=now)
        assert store.step_report(connection, me, build, step="fetch", outcome="fetched", reason=None, now=now) == {
            "state": "judge"
        }
        assert store.step_report(connection, me, build, step="judge", outcome="build", reason=None, now=now) == {
            "state": "fetch"
        }
        store.step_report(connection, me, build, step="fetch", outcome="fetched", reason=None, now=now)
        _decide(desk, connection, {})
        [order] = store.device_orders(connection, UUID(runner.id))
        assert order == {
            "build_id": build,
            "executor": executor.id,
            "channel": CHANNEL,
            "task_id": TASK_ID,
            "org_id": ORG_ID,
            "wg_id": WG_ID,
            "session_id": SESSION_ID,  # the newest main session of the fixed task, never a subagent's
            "kind": "external" if digest else "branch",  # the fixed command of the rule's kind
            "cpus": 4,
            "timeout_seconds": 3600,
            "max_bytes": 8 * 1024**3,
            "head": HEAD,
            "placement": 1,
            "state": "building",
            "replace_refused": True,  # ADR-1774 section 1.4: the hub takes `refused` with this placement
        }
        assert store.device_orders(connection, UUID(executor.id)) == []
        with pytest.raises(HubError):
            store.device_report(connection, UUID(executor.id), build, {"outcome": "started"}, now)
        assert store.device_report(connection, UUID(runner.id), build, {"outcome": "started"}, now) == {
            "state": "building"
        }
        built = {"outcome": "built", "size": 9, "sha256": "c" * 64}
        assert store.device_report(connection, UUID(runner.id), build, built, now) == {"state": "upload"}
        [order] = store.executor_orders(connection, me)
        assert (order["step"], order["device"], order["size"], order["sha256"]) == ("publish", runner.id, 9, "c" * 64)
        store.step_report(connection, me, build, step="publish", outcome="received", reason=None, now=now)
        assert store.device_orders(connection, UUID(runner.id)) == []
        tagged = {"digest": "sha256:" + "d" * 64, "tag": "0.28.3-a2732768-r1"}
        for step in ("judge", "fetch", "publish"):  # the wrong rule kind, and the steps that publish nothing
            wrong = store.step_report(
                connection,
                me,
                build,
                step=step,
                outcome="published",
                reason=None,
                now=now,
                digest=None if digest else tagged["digest"],
                tag=None if digest else tagged["tag"],
            )
            assert wrong == {"state": "publish"}  # fails closed: nothing changes
        if not digest:
            store.step_report(connection, me, build, step="publish", outcome="published", reason=None, now=now)
            assert store.published(connection) == {"published": []}  # a branch rule's image names no digest
        else:  # an external rule's image: its signed digest and revision tag, both or neither
            alone = store.step_report(  # a digest without its tag does not fit: nothing changes
                connection,
                me,
                build,
                step="publish",
                outcome="published",
                reason=None,
                now=now,
                digest=tagged["digest"],
            )
            assert alone == {"state": "publish"}
            store.step_report(
                connection,
                me,
                build,
                step="publish",
                outcome="published",
                reason=None,
                now=now,
                digest=tagged["digest"],
                tag=tagged["tag"],
            )
            [image] = store.published(connection)["published"]
            assert (image["label"], image["digest"], image["tag"], image["head"]) == (
                "api-beta",
                tagged["digest"],
                tagged["tag"],
                HEAD,
            )
        assert _rows(connection)[-1] == ("published", None, 8)
        ended = connection.execute(
            "SELECT detail FROM hub.audit WHERE action = 'central_build.state' ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        assert ended is not None
        expected = {"build_id": build, "label": "api-beta", "state": "published", "reason": None}
        if digest:
            expected.update({"digest": "sha256:" + "d" * 64, "tag": "0.28.3-a2732768-r1"})
        assert ended[0] == expected


def test_no_device_with_room_keeps_the_build_placing(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _listing(monkeypatch, [])
    with records(executor, *BOTH) as connection:
        view = store.RuleView(item())
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) is None  # no task
        _fixed_task(connection)
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) is None


def test_the_device_with_the_lowest_load_is_chosen(
    desk: Desk, executor: Actor, runner: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _builder(desk)
    room = Capacity(vm_memory_budget_mib=16384)
    busy = Load(score=80, measured_at=desk.hub.clock())
    idle = Load(score=10, measured_at=desk.hub.clock())
    found = [
        Candidate(device_id=runner.id, online=True, capacity=room, load=busy),
        Candidate(device_id=second.id, online=True, capacity=room, load=idle),
        Candidate(device_id=second.id, online=False, capacity=room),
        Candidate(device_id=second.id, online=True, capacity=room, below_minimum=True),
        Candidate(device_id=second.id, online=True, capacity=room, unpaid=True),
        Candidate(device_id=second.id, online=True, capacity=room, refused=True),
        Candidate(device_id=second.id, online=True, capacity=replace(room, vm_memory_budget_mib=4096)),
    ]
    asked = _listing(monkeypatch, found)
    with desk.hub.pool.connection() as connection:
        _fixed_task(connection)
        assert store.device_for(connection, store.RuleView(item()), desk.hub.clock(), ONLINE_SECONDS) == second.id
        connection.rollback()
    # a central build is judged as a session is (`run` false) and reads its reservations in `load.refreshed` itself
    # (`reads` none): only the images' placement (`sized`) passes both (#2231)
    assert asked == [(False, True, None)]


def test_with_a_free_figure_on_every_build_device_the_freer_one_is_chosen_not_the_lower_score(
    desk: Desk, executor: Actor, runner: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ML-22 (ADR-2020 D-2020-15): while every eligible build device carries a free figure - `load.candidates` gives it
    only with the switch `placement_free_figure` on - the higher figure orders the builds' devices of equal occupancy
    instead of the lower score (`core.free_key`); one device without a figure keeps the score for the whole
    decision."""
    second = _builder(desk)
    room = Capacity(vm_memory_budget_mib=16384)
    busy = Load(score=80, measured_at=desk.hub.clock())
    idle = Load(score=10, measured_at=desk.hub.clock())
    freer = Candidate(device_id=runner.id, online=True, capacity=room, load=busy, free_milli=900)
    bound = Candidate(device_id=second.id, online=True, capacity=room, load=idle, free_milli=100)
    found: list[Candidate] = []
    _listing(monkeypatch, found)
    with desk.hub.pool.connection() as connection:
        _fixed_task(connection)
        view = store.RuleView(item())
        found[:] = [bound, freer]
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) == runner.id
        found[:] = [bound, replace(freer, free_milli=None)]  # the switch off, or a device without a figure
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) == second.id
        connection.rollback()


@pytest.mark.parametrize("delay", [{"reports_behind": 301.0}, {"prompts_waiting": 3}], ids=["reports", "prompts"])
def test_a_device_whose_runner_is_delayed_takes_a_build_last(
    desk: Desk, executor: Actor, runner: Actor, monkeypatch: pytest.MonkeyPatch, delay: dict[str, Any]
) -> None:
    """A delayed device (`core.delayed`) comes after every other one whatever its score, and still takes the build
    when it is the only one with room. The images and the measuring VMs take the same order (`store.ranked_device`)."""
    second = _builder(desk)
    room = Capacity(vm_memory_budget_mib=16384)
    idle = Load(score=10, measured_at=desk.hub.clock())
    late = Candidate(device_id=runner.id, online=True, capacity=room, load=idle, **delay)
    busy = Candidate(device_id=second.id, online=True, capacity=room, load=replace(idle, score=80))
    found: list[Candidate] = []
    _listing(monkeypatch, found)
    with desk.hub.pool.connection() as connection:
        _fixed_task(connection)
        view = store.RuleView(item())
        found[:] = [late, busy]
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) == second.id
        found[:] = [late, replace(busy, online=False)]
        assert store.device_for(connection, view, desk.hub.clock(), ONLINE_SECONDS) == runner.id
        connection.rollback()


FITTING = {
    "vm_memory_budget_mib": 65536,
    "memory_free_mib": 12000,
    "disk_container_free_mib": 200_000,
    "disk_container_growth_mib": 0,
}
"""A device with RAM and disk for one build of four cores (8192 MiB), each figure measured."""


@pytest.mark.parametrize(
    ("change", "cpu", "fits"),
    [
        ({}, 10, True),
        ({}, 60, False),  # 3.2 of 8 cores free
        ({"memory_free_mib": 8000}, 10, False),
        ({"disk_container_free_mib": 21_000}, 10, False),  # above the reserve by less than a start takes
    ],
    ids=["room", "full by CPU", "full by RAM", "full by disk"],
)
def test_a_build_is_placed_by_cpu_ram_and_disk_and_never_by_a_number_of_vms(  # noqa: PLR0917 - fixtures and the case
    desk: Desk,
    executor: Actor,
    runner: Actor,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, int],
    cpu: int,
    fits: bool,
) -> None:
    """ADR-2928: a device takes a build of four cores exactly when its own CPU, RAM and disk hold it."""
    load_now = Load(score=cpu, measured_at=desk.hub.clock(), cpu_use_pct=cpu, memory_use_pct=10)
    capacity = Capacity.of({**FITTING, **change})
    _listing(monkeypatch, [Candidate(device_id=runner.id, online=True, capacity=capacity, load=load_now, cores=8)])
    with desk.hub.pool.connection() as connection:
        _fixed_task(connection)
        found = store.device_for(connection, store.RuleView(item()), desk.hub.clock(), ONLINE_SECONDS)
        assert found == (runner.id if fits else None)
        connection.rollback()


def test_a_placed_build_is_counted_until_the_device_s_measurement_holds_it(
    desk: Desk, executor: Actor, runner: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The RAM of a build whose VM the device has not sampled, or sampled only after it measured, is taken beside the
    measured figures; one it sampled before is in them already and counts once."""
    now = desk.hub.clock()
    capacity = Capacity.of({**FITTING, "disk_measured_s": int(now.timestamp())})
    _listing(monkeypatch, [Candidate(device_id=runner.id, online=True, capacity=capacity)])
    with desk.hub.pool.connection() as connection:
        _fixed_task(connection)

        def chosen(seen: datetime | None) -> str | None:
            placed = {runner.id: [(4, seen)]}
            return store.device_for(connection, store.RuleView(item()), now, ONLINE_SECONDS, placed)

        assert chosen(None) is None
        assert chosen(now) is None
        assert chosen(now - timedelta(seconds=1)) == runner.id
        connection.rollback()


def _sample(
    connection: psycopg.Connection[Any],
    vm: str,
    device: str,
    *,
    first: datetime,
    recorded: datetime,
    session: str = SESSION_ID,
    cpus: int = 4,
    check: str = store.BUILD_CHECK,
    head: str | None = None,
    state: str = "active",
) -> None:
    """The records of a CI VM's samples, as the outbox writes them: `first` by the device's clock, `recorded` by the
    hub's."""
    connection.execute(
        "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)"
        " VALUES (%s, %s, 'ci', %s, %s, %s, %s)",
        (vm, session, device, cpus, first, recorded),
    )
    connection.execute(
        "INSERT INTO hub.workvm_assignment"
        " (vm_id, session_id, device_id, ts, role, executing, check_id, check_name, head_sha)"
        " VALUES (%s, %s, %s, %s, 'ci', true, 'ck-0123456789ab', %s, %s)",
        (vm, session, device, first, check, head),
    )
    connection.execute(
        "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)"
        " VALUES ('workvm', %s, %s, %s, %s, %s)",
        (vm, first, device, session, state),
    )


def test_a_placed_build_takes_the_first_sample_of_its_own_vm(
    desk: Desk, executor: Actor, runner: Actor, records: Any
) -> None:
    """`store._sampled`: only an existing VM of a central build of the same device, task and cores that was recorded
    after the placement stands for the build, and each VM for one build, the oldest first."""
    now = desk.hub.clock()
    ahead = now + timedelta(minutes=2)  # the device's clock
    second = timedelta(seconds=1)
    other = _builder(desk)
    with records(executor) as connection:
        _fixed_task(connection)
        build = store.Working(runner.id, TASK_ID, 4, now)

        def seen(*working: store.Working) -> list[Any]:
            return store._sampled(connection, list(working)).get(runner.id, [])

        assert store._sampled(connection, []) == {}
        assert seen(build) == [(4, None)]
        after = now + second
        _sample(connection, "wvm-00000001", runner.id, first=ahead, recorded=now)  # not after the placement
        _sample(connection, "wvm-00000002", runner.id, first=ahead, recorded=after, state="deleted")
        _sample(connection, "wvm-00000003", runner.id, first=ahead, recorded=after, head=HEAD)  # a repository's check
        _sample(connection, "wvm-00000004", runner.id, first=ahead, recorded=after, check="light")
        _sample(connection, "wvm-00000005", runner.id, first=ahead, recorded=after, cpus=2)
        _sample(connection, "wvm-00000006", other.id, first=ahead, recorded=after)
        assert seen(build) == [(4, None)]
        _sample(connection, "wvm-00000007", runner.id, first=ahead, recorded=after)
        assert seen(build) == [(4, ahead)]
        later = store.Working(runner.id, TASK_ID, 4, now + second / 2)
        assert seen(later, build) == [(4, ahead), (4, None)]  # one VM stands for one build
        _sample(connection, "wvm-00000008", runner.id, first=ahead + second, recorded=after + second)
        assert seen(later, build) == [(4, ahead), (4, ahead + second)]


def test_a_placed_build_counts_through_a_late_start_on_a_device_whose_clock_runs_ahead(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The device has the RAM of one build and its clock runs two minutes ahead. The second build waits in the pass that
    places the first, in later passes with fresh measurements while the first one's VM has not started, and with the
    measurement of the VM's first sample; the next measurement holds the VM, and its own figures decide."""
    other = "01a27e33-0000-7000-8000-0000000000e9"
    wired.append({**item(rule_id=other, label="api-stg"), "rule": {**RULE, "image": "example-org/web"}})
    ahead = timedelta(minutes=2)
    found: list[Candidate] = []
    _listing(monkeypatch, found)

    def measure() -> datetime:
        at = desk.hub.clock() + ahead
        capacity = Capacity.of({**FITTING, "disk_measured_s": int(at.timestamp())})
        found[:] = [Candidate(device_id=runner.id, online=True, capacity=capacity)]
        return at

    def states(connection: psycopg.Connection[Any]) -> list[str]:
        _decide(desk, connection, {})
        return sorted(build.state for build in store.newest(connection, [RULE_ID, other]).values())

    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        _decide(desk, connection, {RULE_ID: store.Read(HEAD), other: store.Read(NEWER)})
        now, me = desk.hub.clock(), UUID(executor.id)
        for order in store.executor_orders(connection, me):
            store.step_report(connection, me, order["build_id"], step="judge", outcome="build", reason=None, now=now)
            store.step_report(connection, me, order["build_id"], step="fetch", outcome="fetched", reason=None, now=now)
        measure()
        assert states(connection) == [loop.BUILDING, loop.PLACING]
        for _ in range(3):  # the VM has not started: every measurement still shows the room free
            desk.hub.clock.advance(20)
            measure()
            assert states(connection) == [loop.BUILDING, loop.PLACING]
        first = measure()
        _sample(connection, "wvm-00000001", runner.id, first=first, recorded=desk.hub.clock())
        assert states(connection) == [loop.BUILDING, loop.PLACING]
        desk.hub.clock.advance(20)
        measure()  # after the sample: the reported free RAM is what the running VM left
        assert states(connection) == [loop.BUILDING, loop.BUILDING]


def test_losses_and_the_removal_of_a_rule(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(store, "device_for", lambda connection, rule, now, seconds, placed, **_: runner.id)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        now, me = desk.hub.clock(), UUID(executor.id)
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        [build] = [order["build_id"] for order in store.executor_orders(connection, me)]
        store.step_report(connection, me, build, step="judge", outcome="build", reason=None, now=now)
        store.step_report(connection, me, build, step="fetch", outcome="fetched", reason=None, now=now)
        _decide(desk, connection, {})
        assert _rows(connection)[-1][0] == "building"
        # the device goes offline: lost, placed again
        connection.execute("UPDATE hub.device_presence SET disconnected_at = now() WHERE device_id = %s", (runner.id,))
        _decide(desk, connection, {})
        assert [row[:2] for row in _rows(connection)[-2:]] == [("placing", "lost"), ("building", None)]
        # the executor goes offline: the build ends executor_lost, the next poll judges the same head again
        connection.execute(
            "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
            (now - timedelta(seconds=ONLINE_SECONDS + 1), executor.id),
        )
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert [row[:2] for row in _rows(connection)[-2:]] == [("error", "executor_lost"), ("waiting", None)]
        # the rule is removed: the waiting build ends, no head is read any more
        wired[:] = [item(2, removed=True)]
        assert store.to_read(connection) == []
        _decide(desk, connection, {RULE_ID: store.Read(NEWER)})
        assert _rows(connection)[-1][:2] == ("superseded", "rule_removed")
        # the executor still reads the removal, though no build of it is ordered any more
        assert store.executor_section(connection, me) == {"builds": [], "build_rules": [item(2, removed=True)]}


# -- ADR-1774 section 1.4: a VM the device refused before it existed -------------------------------------------------


def _targets(monkeypatch: pytest.MonkeyPatch, *devices: Actor, unpaid: frozenset[str] = frozenset()) -> None:
    """The candidates of the build's workgroup: each device with room for the rule's four cores; `unpaid` the devices
    of an organization whose credit is used up (the global denial: no device of it takes the build)."""
    room = Capacity(vm_memory_budget_mib=16384, vm_memory_used_mib=0)
    found = [
        Candidate(device_id=device.id, online=True, capacity=room, unpaid=device.id in unpaid) for device in devices
    ]
    _listing(monkeypatch, found)


def _refused(build: str, placement: int) -> dict[str, Any]:
    return {"build_id": build, "outcome": "failed", "reason": loop.REFUSED, "placement": placement}


def _newest(connection: psycopg.Connection[Any]) -> loop.Build:
    return store.newest(connection, [RULE_ID])[RULE_ID]


def _pass_at(
    connection: psycopg.Connection[Any], at: datetime, heads: dict[str, store.Read] | None = None
) -> store.Changes:
    """A pass of the loop at `at`, every device having sent its heartbeat then and moved its `updated_at`, as a
    changed capacity report does (Review 1 at a2d6daa7); the candidates' capacity itself comes from `_targets`. No
    report brings a refusing device back before its hold ended."""
    connection.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", (at,))
    connection.execute("UPDATE hub.device SET updated_at = %s", (at,))
    return store.decide(connection, root_public(), heads or {}, at, ONLINE_SECONDS)


@pytest.mark.parametrize("targets", [1, 2])
def test_a_refused_vm_goes_to_another_device_and_waits_visibly_on_one(  # noqa: PLR0917 - fixtures and the case
    desk: Desk,
    executor: Actor,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
    targets: int,
) -> None:
    """The comparison of section 6 for the build VM: with two eligible devices the VM device A refused goes to device B
    in the next pass, whatever A reports meanwhile (Review 1 at bac770a8 and a2d6daa7); with one it waits `placing` with
    the reason `refused` (visible in its row, its audit row and the executor's order) through every pass of the hold
    and starts on A in the first pass after it. Both end in the same state, `building` on an eligible device at
    placement 2, with the same rows; no command ran on A, so nothing ran twice."""
    devices = [runner] if targets == 1 else [runner, _builder(desk)]
    _targets(monkeypatch, *devices)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        first = _newest(connection)
        assert (first.state, first.placements) == (loop.BUILDING, 1)
        refusing = UUID(str(first.device))
        [order] = store.device_orders(connection, refusing)
        assert order[store.REPLACES] is True
        now = desk.hub.clock()
        assert store.device_report(connection, refusing, build, {"outcome": "started"}, now) == {"state": "building"}
        assert store.device_report(connection, refusing, build, _refused(build, 1), now) == {"state": "placing"}
        assert _last_audit(connection) == {
            "build_id": build,
            "label": "api-beta",
            "state": "placing",
            "reason": "refused",
        }
        assert store.device_orders(connection, refusing) == []  # the refusing device forgets its placement
        [ordered] = store.executor_orders(connection, UUID(executor.id))
        assert (ordered["state"], ordered["step"]) == ("placing", None)  # the executor serves no head meanwhile
        hold = store.refusal_hold()
        assert hold == 2 * jobs.INTERVAL_SECONDS  # the setting's default (60 s) is below the floor of two intervals
        # the next pass: the job sleeps its interval after a pass ends and reads its clock after the heads, so it comes
        # more than one interval after a refusal right behind the previous pass (Review 1 at d6b2f1c7)
        _pass_at(connection, now + timedelta(seconds=jobs.INTERVAL_SECONDS + 5))
        placed = _newest(connection)
        if targets == 1:  # no eligible device but the refusing one, held: it waits visibly through the hold
            assert (placed.state, placed.reason, placed.device) == (loop.PLACING, loop.REFUSED, str(refusing))
            assert _pass_at(connection, now + timedelta(seconds=hold - 1)).rows == 0
            _pass_at(connection, now + timedelta(seconds=hold))  # the first pass after the hold
            placed = _newest(connection)
        assert (placed.state, placed.placements, placed.reason) == (loop.BUILDING, 2, None)
        assert placed.device == (
            str(refusing) if targets == 1 else next(d.id for d in devices if d.id != str(refusing))
        )
        [again] = store.device_orders(connection, UUID(placed.device))
        assert (again["placement"], again["state"]) == (2, "building")
        assert [row[:2] for row in _rows(connection)[-3:]] == [
            ("building", None),
            ("placing", "refused"),
            ("building", None),
        ]


def test_a_stale_or_repeated_refusal_never_moves_a_later_placement(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicate and lost messages: the refusing device sends its kept outcome again until it reads its new state, and
    a late copy of placement 1 may arrive after placement 2 began - on the same device or on another one."""
    second = _builder(desk)
    _targets(monkeypatch, runner, second)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        refusing = UUID(str(_newest(connection).device))
        now = desk.hub.clock()
        store.device_report(connection, refusing, build, _refused(build, 1), now)
        assert store.device_report(connection, refusing, build, _refused(build, 1), now) == {"state": "placing"}
        rows = len(_rows(connection))
        _decide(desk, connection, {})
        current = UUID(str(_newest(connection).device))
        assert current != refusing
        with pytest.raises(HubError):  # the earlier device's late copy: not its build any more
            store.device_report(connection, refusing, build, _refused(build, 1), now)
        assert store.device_report(connection, current, build, _refused(build, 1), now) == {"state": "building"}
        assert len(_rows(connection)) == rows + 1  # only the placement on the other device
        built = {"outcome": "built", "size": 9, "sha256": "c" * 64}
        assert store.device_report(connection, current, build, built, now) == {"state": "upload"}
        assert store.device_report(connection, current, build, _refused(build, 2), now) == {"state": "upload"}


def test_a_refused_vm_is_not_placed_on_a_denied_device_and_other_failures_stay_final(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed: a device of an organization without credit takes no build (it waits `refused`), and a device's
    `error` - a VM refused for credit, rights or size, a lost VM, an ambiguous end - or a real command failure ends the
    build as before, without another placement."""
    second = _builder(desk)
    _targets(monkeypatch, runner, second, unpaid=frozenset({runner.id, second.id}))
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        assert _newest(connection).state == loop.PLACING  # denied everywhere: never placed
        _targets(monkeypatch, runner, second, unpaid=frozenset({second.id}))
        _decide(desk, connection, {})
        assert _newest(connection).device == runner.id
        now = desk.hub.clock()
        store.device_report(connection, UUID(runner.id), build, _refused(build, 1), now)
        _decide(desk, connection, {})  # the only other device is denied: it waits, visibly
        assert (_newest(connection).state, _newest(connection).reason) == (loop.PLACING, loop.REFUSED)
        _targets(monkeypatch, runner, second)
        _decide(desk, connection, {})
        assert (_newest(connection).device, _newest(connection).placements) == (second.id, 2)
        failed = {"outcome": "failed", "reason": "error"}
        assert store.device_report(connection, UUID(second.id), build, failed, now) == {"state": "failed"}
        _decide(desk, connection, {})
        assert (_newest(connection).state, _newest(connection).reason) == (loop.FAILED, "error")  # never placed again


def test_a_refused_build_of_a_removed_rule_ends_and_no_device_is_ordered_it(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancellation while the VM waits for another device: the build ends `superseded` like every placing build of a
    removed rule, and neither the refusing device nor another one gets an order."""
    second = _builder(desk)
    _targets(monkeypatch, runner)  # only the first device for now
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = _fetched(desk, connection, executor)
        _decide(desk, connection, {})
        store.device_report(connection, UUID(runner.id), build, _refused(build, 1), desk.hub.clock())
        wired[:] = [item(2, removed=True)]
        _targets(monkeypatch, runner, second)
        _decide(desk, connection, {})
        assert _rows(connection)[-1][:2] == ("superseded", store.RULE_REMOVED)
        assert store.device_orders(connection, UUID(runner.id)) == []
        assert store.device_orders(connection, UUID(second.id)) == []


def test_a_head_whose_placements_were_all_refused_waits_for_a_device_instead_of_ending(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1774 section 1.4 (Review 1 at bac770a8 and a2d6daa7): four refusals end the build `error` with `refused`
    within the bound of placements, but nothing ran, so the next poll judges the same head again; the fourth refusal
    holds the device out of the new build too, which waits `placing` through the hold and is placed after it."""
    _targets(monkeypatch, runner)
    hold = timedelta(seconds=store.refusal_hold() + 60)  # the first pass after a hold
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        now = desk.hub.clock()
        build = _fetched(desk, connection, executor)
        at = now
        for placement in range(1, loop.MAX_PLACEMENTS + 1):
            at = now + hold * (placement - 1)
            _pass_at(connection, at)
            assert (_newest(connection).state, _newest(connection).placements) == (loop.BUILDING, placement)
            store.device_report(connection, UUID(runner.id), build, _refused(build, placement), at)
        assert (_newest(connection).state, _newest(connection).reason) == (loop.ERROR, loop.REFUSED)
        later = at + timedelta(seconds=10)
        _pass_at(connection, later, {RULE_ID: store.Read(HEAD)})  # the same head again
        again = _newest(connection)
        assert (again.id != build, again.head, again.state) == (True, HEAD, loop.JUDGE)
        me = UUID(executor.id)
        store.step_report(connection, me, again.id, step="judge", outcome="build", reason=None, now=later)
        store.step_report(connection, me, again.id, step="fetch", outcome="fetched", reason=None, now=later)
        held = timedelta(seconds=store.refusal_hold())
        late = at + held - timedelta(seconds=1)  # the fourth refusal holds the device out of the new build too
        assert _pass_at(connection, late).rows == 0
        assert (_newest(connection).state, _newest(connection).placements) == (loop.PLACING, 0)
        _pass_at(connection, at + held)
        placed = _newest(connection)
        assert (placed.id, placed.state, placed.device, placed.placements) == (again.id, loop.BUILDING, runner.id, 1)


def test_the_refusals_are_read_from_a_fixed_number_of_the_rules_newest_rows(
    desk: Desk, executor: Actor, *, runner: Actor, records: Any
) -> None:
    """The cost of `store.refusing` does not grow with the rule's history (Review 1 at a2d6daa7): it reads the rule's
    newest `REFUSAL_ROWS` rows only, so a refusal older than them - far older than the hold - is not read."""
    now = desk.hub.clock()
    with records(executor) as connection:
        refused = loop.Build(
            "01a27e33-0000-7000-8000-0000000000a1", RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.PLACING,
            reason=loop.REFUSED, executor=executor.id, device=runner.id, placements=1,
        )  # fmt: skip
        store.append(connection, refused, now)
        placing = replace(refused, reason=None, device=None)
        assert store.refusing(connection, [placing], now) == {RULE_ID: frozenset({runner.id})}
        assert store.refusing(connection, [placing], now + timedelta(seconds=store.refusal_hold())) == {}
        assert store.refusing(connection, [replace(placing, head=NEWER)], now) == {}  # another head
        for number in range(store.REFUSAL_ROWS):  # newer rows of the same rule push the refusal out of the window
            store.append(connection, replace(refused, id=f"01a27e33-0000-7000-8000-{number:012d}", reason=None), now)
        assert store.refusing(connection, [placing], now) == {}
        assert store.refusing(connection, [], now) == {}


def test_a_build_of_a_replaced_version_is_ordered_through_the_seam(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with records(executor, *BOTH) as connection:
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        wired[:] = [item(2)]
        assert store.executor_orders(connection, UUID(executor.id)) == []  # the seam has no older version yet
        monkeypatch.setattr(seams, "items", lambda connection, wanted: {key: item(key[1]) for key in wanted})
        [order] = store.executor_orders(connection, UUID(executor.id))
        assert order["rule"]["version"] == 1


def test_two_builds_placed_in_one_pass_count_against_the_room_of_a_device(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A device with room for one build of four cores gets one of two builds placed in the same pass."""
    other = "01a27e33-0000-7000-8000-0000000000e9"
    wired.append({**item(rule_id=other, label="api-stg"), "rule": {**RULE, "image": "example-org/web"}})
    room = Capacity(vm_memory_budget_mib=10240, vm_memory_used_mib=0)
    _listing(monkeypatch, [Candidate(device_id=runner.id, online=True, capacity=room)])
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        _decide(desk, connection, {RULE_ID: store.Read(HEAD), other: store.Read(NEWER)})
        now, me = desk.hub.clock(), UUID(executor.id)
        for order in store.executor_orders(connection, me):
            store.step_report(connection, me, order["build_id"], step="judge", outcome="build", reason=None, now=now)
            store.step_report(connection, me, order["build_id"], step="fetch", outcome="fetched", reason=None, now=now)
        _decide(desk, connection, {})
        states = sorted(build.state for build in store.newest(connection, [RULE_ID, other]).values())
        assert states == [loop.BUILDING, loop.PLACING]  # 10 GiB: room for one build of 4 cores only
        _decide(desk, connection, {})  # the next pass counts the build already on the device
        states = sorted(build.state for build in store.newest(connection, [RULE_ID, other]).values())
        assert states == [loop.BUILDING, loop.PLACING]
        wired[:] = [{**view, "version": 2} for view in wired]  # both re-signed: their builds keep version 1
        reads: list[list[tuple[str, int]]] = []

        def stored(connection: Any, wanted: Any) -> dict[tuple[str, int], dict[str, Any]]:
            reads.append(sorted(wanted))
            return {key: item(key[1]) for key in wanted}

        monkeypatch.setattr(seams, "items", stored)
        _decide(desk, connection, {})
        assert reads == [sorted([(RULE_ID, 1), (other, 1)])]  # one read of the pass for the placed and the placing
        states = sorted(build.state for build in store.newest(connection, [RULE_ID, other]).values())
        assert states == [loop.BUILDING, loop.PLACING]


def test_the_passes_take_one_lock(desk: Desk, migrated_db: HubDatabase) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.lock(connection)
        with migrated_db.admin() as other:
            assert other.execute("SELECT pg_try_advisory_lock(%s)", (store.LOCK,)).fetchone() == (False,)


def test_a_pass_leaves_the_builds_to_the_pass_that_runs(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, migrated_db: HubDatabase
) -> None:
    """A pass of a second hub process never waits for the pass that runs: it writes nothing, and the next pass decides
    from the same rows (module docstring of the store, **Locks**)."""
    with records(executor, *BOTH) as connection, migrated_db.admin(autocommit=False) as other:
        connection.execute("SET LOCAL lock_timeout = '2s'")  # a wait for the lock of the passes would fail the pass
        other.execute("SELECT pg_advisory_xact_lock(%s)", (store.LOCK,))  # another pass runs
        changes = _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        assert (changes.rows, changes.told, _rows(connection)) == (0, set(), [])
        other.rollback()
        assert _decide(desk, connection, {RULE_ID: store.Read(HEAD)}).rows == 2  # the next pass judges the head


def _first_build(connection: psycopg.Connection[Any]) -> str:
    found = connection.execute("SELECT id FROM hub.central_build ORDER BY n LIMIT 1").fetchone()
    assert found is not None
    return str(found[0])


def test_a_report_takes_the_lock_of_its_build_alone(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, migrated_db: HubDatabase
) -> None:
    """The P1 of 2026-12-18 (module docstring of the store, **Locks**): a report never waits for a pass, which holds
    `LOCK`, nor for a report of another build; it holds its own build's lock to its commit."""
    with records(executor, *BOTH) as connection:
        build = "01a27e33-0000-7000-8000-00000000b00a"
        judged = loop.Build(build, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.JUDGE, executor=executor.id)
        store.append(connection, judged, desk.hub.clock())  # no pass in this transaction: it holds no `LOCK`
        connection.execute("SET LOCAL lock_timeout = '2s'")  # a wait for a lock the report must not take fails it
        with migrated_db.admin(autocommit=False) as other:
            other.execute("SELECT pg_advisory_xact_lock(%s)", (store.LOCK,))  # a pass runs
            other.execute(store.BUILD_LOCK, (store.LOCK, "01a27e33-0000-7000-8000-00000000b009"))  # another build's
            answer = store.step_report(
                connection, UUID(executor.id), build, step="judge", outcome="build", reason=None, now=desk.hub.clock()
            )
            assert answer == {"state": "fetch"}
            held = other.execute(store.TRY_BUILD_LOCK, (store.LOCK, build)).fetchone()
            assert held == (False,)  # the report holds its build's lock to its commit
            other.rollback()


def test_a_pass_leaves_a_build_a_report_holds_to_its_next_pass(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, migrated_db: HubDatabase
) -> None:
    """A pass never waits for a build's lock: a build a report holds keeps its row - a new head is not judged, a removal
    not carried out - and the next pass decides it from its newest row."""
    with records(executor) as connection:  # no records: the build waits
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        build = _first_build(connection)
        with migrated_db.admin(autocommit=False) as other:
            other.execute(store.BUILD_LOCK, (store.LOCK, build))  # a report of the build runs
            assert _decide(desk, connection, {RULE_ID: store.Read(NEWER)}).rows == 0  # the active build is held
            wired[:] = [item(2, removed=True)]
            assert _decide(desk, connection, {}).rows == 0  # the waiting build of the removed rule is held too
            assert _rows(connection) == [("waiting", None, 1)]
            other.rollback()
        assert _decide(desk, connection, {}).rows == 1
        assert _rows(connection)[-1] == ("superseded", "rule_removed", 2)


BUILT = {"outcome": "built", "size": 9, "sha256": "c" * 64}


def test_a_report_of_a_build_the_pass_changes_runs_while_the_pass_is_open(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect of Review 1 at bc6e3942 (module docstring of the store, **Locks**): a pass decides without a build's
    lock and claims a build only at its end, so a report of a build the pass changes - here a device that went offline
    reports its build `built` while the pass already decided it `lost` - runs while the pass is open and never waits for
    it; the pass then keeps none of that build's rows, and its next pass decides from the report's row."""
    _listing(monkeypatch, [])
    lost: Actor = desk.fleet.platform_device()[0]  # never online: its build is lost at every pass
    build = "01a27e33-0000-7000-8000-00000000b00b"
    with migrated_db.admin(autocommit=False) as connection:  # committed: the report's own transaction reads it
        _fixed_task(connection)
        building = loop.Build(
            build, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.BUILDING, executor=executor.id, device=lost.id
        )
        store.append(connection, replace(building, placements=1), desk.hub.clock())
        connection.commit()
    answers: list[dict[str, Any]] = []
    decided = store.last_reads

    def report_meanwhile(connection: psycopg.Connection[Any], rule_ids: Any) -> dict[str, tuple[Any, ...]]:
        # here the pass has decided its losses: the build is `placing` in its rows
        with migrated_db.admin(autocommit=False) as other:
            other.execute("SET LOCAL lock_timeout = '1s'")  # a wait for a lock the pass holds fails the report
            answers.append(store.device_report(other, UUID(lost.id), build, BUILT, desk.hub.clock()))
            other.commit()
        return decided(connection, rule_ids)

    monkeypatch.setattr(store, "last_reads", report_meanwhile)
    with desk.hub.pool.connection() as connection, connection.transaction():
        changes = _decide(desk, connection, {})
    assert answers == [{"state": "upload"}]  # the report did not wait for the open pass
    assert (changes.rows, changes.busy, changes.told) == (0, {build}, set())  # the pass keeps none of its rows
    monkeypatch.setattr(store, "last_reads", decided)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert _decide(desk, connection, {}).rows == 1  # the next pass, from the report's row
    with migrated_db.admin() as connection:
        assert _rows(connection) == [("building", None, 1), ("upload", None, 2), ("placing", "lost", 3)]


def test_a_pass_places_no_build_a_report_holds(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    records: Any,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The placements run last in a pass and claim each build like every other row (`store._place`): a placing build
    whose lock a report holds stays placing, and the next pass places it."""
    monkeypatch.setattr(store, "device_for", lambda connection, rule, now, seconds, placed, **_: runner.id)
    with records(executor, *BOTH) as connection:
        _fixed_task(connection)
        build = "01a27e33-0000-7000-8000-00000000b00c"
        placing = loop.Build(build, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.PLACING, executor=executor.id)
        store.append(connection, placing, desk.hub.clock())
        with migrated_db.admin(autocommit=False) as other:
            other.execute(store.BUILD_LOCK, (store.LOCK, build))  # a report of the build runs
            changes = _decide(desk, connection, {})
            assert (changes.rows, changes.busy) == (0, {build})
            other.rollback()
        assert _decide(desk, connection, {}).rows == 1
        assert _rows(connection)[-1] == ("building", None, 2)


def test_a_device_report_waits_for_the_lock_of_its_build(
    desk: Desk, executor: Actor, *, runner: Actor, records: Any, migrated_db: HubDatabase
) -> None:
    """Review 2 at d73d54d5 (a report without `lock_build` survived): a device's report takes its build's lock before
    it reads the build, so it waits for a pass that claimed the build or another report of it, and holds the lock to its
    commit - two reports of one build never decide from the same row."""
    build = "01a27e33-0000-7000-8000-00000000b00d"
    building = loop.Build(
        build, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.BUILDING, executor=executor.id, device=runner.id
    )
    with records(executor) as connection, migrated_db.admin(autocommit=False) as other:
        store.append(connection, replace(building, placements=1), desk.hub.clock())
        connection.execute("SET LOCAL lock_timeout = '200ms'")
        other.execute(store.BUILD_LOCK, (store.LOCK, build))  # a pass claimed the build, or another report holds it
        with pytest.raises(psycopg.errors.LockNotAvailable), connection.transaction():
            store.device_report(connection, UUID(runner.id), build, BUILT, desk.hub.clock())
        other.rollback()
        assert store.device_report(connection, UUID(runner.id), build, BUILT, desk.hub.clock()) == {"state": "upload"}
        assert other.execute(store.TRY_BUILD_LOCK, (store.LOCK, build)).fetchone() == (False,)  # held to its commit
        other.rollback()
        assert _rows(connection) == [("building", None, 1), ("upload", None, 2)]


LOST_EXECUTOR = "01a27e33-0000-7000-8000-0000000000ea"
"""A device that is no central executor: a build it judges is lost at the next pass (`store._losses`)."""


def test_a_waiting_build_does_not_start_beside_a_build_the_pass_may_not_change(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any, migrated_db: HubDatabase
) -> None:
    """Review 2 at d73d54d5 (`_advance` without the builds as the pass read them survived): a pass decides another
    rule's running build of the same image and head ended, but a report holds that build, so the pass keeps none of
    that rule's rows and the build still runs; the waiting build therefore does not start beside it in that pass. Only
    once the ended row is the one a pass reads does the waiting build go to `judge`."""
    other_rule = "01a27e33-0000-7000-8000-0000000000e9"
    wired.append(item(rule_id=other_rule, label="api-stg"))  # the same image, read at the same head
    running, waiting = "01a27e33-0000-7000-8000-00000000b00e", "01a27e33-0000-7000-8000-00000000b00f"
    with records(executor, *BOTH) as connection:
        now = desk.hub.clock()
        judged = loop.Build(
            running, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.JUDGE, executor=LOST_EXECUTOR
        )
        store.append(connection, judged, now)
        store.append(
            connection, loop.Build(waiting, other_rule, 1, "api-stg", "example-org/api", HEAD, loop.WAITING), now
        )
        with migrated_db.admin(autocommit=False) as other:
            other.execute(store.BUILD_LOCK, (store.LOCK, running))  # a report of the running build
            changes = _decide(desk, connection, {})
            assert (changes.rows, changes.busy) == (0, {running})  # the loss is left to the next pass
            other.rollback()
        newest = store.newest(connection, [RULE_ID, other_rule])
        assert (newest[RULE_ID].state, newest[other_rule].state) == (loop.JUDGE, loop.WAITING)
        assert _decide(desk, connection, {}).rows == 1  # the loss; the pass read the build running
        newest = store.newest(connection, [RULE_ID, other_rule])
        assert (newest[RULE_ID].state, newest[other_rule].state) == (loop.ERROR, loop.WAITING)
        assert _decide(desk, connection, {}).rows == 1
        assert store.newest(connection, [other_rule])[other_rule].state == loop.JUDGE


def _audit_lock_free(database: HubDatabase) -> bool:
    with database.admin(autocommit=False) as other:
        found = other.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
        other.rollback()
    return found == (True,)


def test_a_pass_takes_the_audit_lock_only_right_before_its_claims(
    desk: Desk,
    executor: Actor,
    *,
    wired: list[dict[str, Any]],
    records: Any,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 at d73d54d5 (a pass without `audit_kept` survived): a pass that records a read and decides two rows
    keeps their audit rows (`agent_hub.audit.chain.held`), so the hub's other audited writes never wait for it while it
    decides; it takes the audit lock only right before its claims (`store._audit_lock`) and appends the rows last."""
    seen: list[bool] = []
    taken = store._audit_lock

    def checked(connection: psycopg.Connection[Any], builds: Any, changes: store.Changes) -> None:
        seen.append(_audit_lock_free(migrated_db))  # the pass has recorded the read and decided `waiting` and `judge`
        taken(connection, builds, changes)
        seen.append(_audit_lock_free(migrated_db))

    monkeypatch.setattr(store, "_audit_lock", checked)
    with records(executor, *BOTH) as connection:
        assert _decide(desk, connection, {RULE_ID: store.Read(HEAD)}).rows == 2
        assert seen == [True, False]
        actions = connection.execute(
            "SELECT action FROM hub.audit WHERE action LIKE 'central_build.%%' ORDER BY seq"
        ).fetchall()
        assert [row[0] for row in actions] == [store.READ_AUDIT, store.AUDIT, store.AUDIT]
        assert not _audit_lock_free(migrated_db)  # held to the pass's commit


def test_a_pass_waits_for_the_audit_lock_without_a_lock_of_a_build(
    desk: Desk,
    executor: Actor,
    *,
    runner: Actor,
    wired: list[dict[str, Any]],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 at d73d54d5: a pass that will place a build takes the audit lock (the placement's lock) before it
    claims the build, so while another audited write holds that lock the pass waits holding no build's lock, and a
    report of the build never waits for that wait; the pass places the build once the lock is free."""
    monkeypatch.setattr(store, "device_for", lambda connection, rule, now, seconds, placed, **_: runner.id)
    build = "01a27e33-0000-7000-8000-00000000b010"
    with migrated_db.admin(autocommit=False) as connection:  # committed: the pass's own transaction reads it
        _fixed_task(connection)
        placing = loop.Build(build, RULE_ID, 1, "api-beta", "example-org/api", HEAD, loop.PLACING, executor=executor.id)
        store.append(connection, placing, desk.hub.clock())
        connection.commit()
    answers: list[store.Changes] = []

    def run_pass() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            answers.append(_decide(desk, connection, {}))

    with migrated_db.admin(autocommit=False) as writer:
        writer.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # another audited write of the hub
        worker = threading.Thread(target=run_pass)
        worker.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not _waits_for_a_lock(migrated_db):
            time.sleep(0.01)
        assert _waits_for_a_lock(migrated_db)  # the pass waits for the audit lock
        with migrated_db.admin(autocommit=False) as reporter:
            found = reporter.execute(store.TRY_BUILD_LOCK, (store.LOCK, build)).fetchone()
            reporter.rollback()
        assert found == (True,)  # the pass holds no lock of the build while it waits
        writer.rollback()
        worker.join(timeout=10)
    assert [changes.rows for changes in answers] == [1]
    with migrated_db.admin() as connection:
        assert _rows(connection) == [("placing", None, 1), ("building", None, 2)]


def _waits_for_a_lock(database: HubDatabase) -> bool:
    with database.admin() as other:
        found = other.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND database ="
            " (SELECT oid FROM pg_database WHERE datname = current_database())"
        ).fetchone()
    return found is not None and found[0] > 0


def test_a_pass_leaves_a_build_changed_since_it_read_it(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """`Changes.claim`: a build the pass read changes only while it is still the row the pass read; one that changed
    since is left for the rest of the pass, a build the pass created is its own."""
    with records(executor) as connection:
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        build = _first_build(connection)
        stale = store.Changes(read={build: 0})  # the pass read the build before its row 1
        assert not stale.claim(connection, build)
        assert not stale.claim(connection, build)  # busy for the rest of the pass
        found = store.build_of(connection, build)
        assert found is not None
        stale.first[RULE_ID] = found
        builds: dict[str, loop.Build] = {RULE_ID: found}
        fresh_build = replace(found, id=BUILD_OF_VERSION)
        stale.put(builds, RULE_ID, loop.ended(found, loop.SUPERSEDED, store.RULE_REMOVED))
        stale.put(builds, RULE_ID, fresh_build)  # the new build of the rule's rows goes with them
        assert builds == {RULE_ID: fresh_build}  # decided, not yet appended
        stale.commit(connection, builds, desk.hub.clock())
        assert (builds, stale.rows, stale.kept, _rows(connection)) == ({RULE_ID: found}, 0, {}, [("waiting", None, 1)])
        placed = replace(found, state=loop.BUILDING, device=executor.id)
        assert not stale.place(connection, builds, RULE_ID, placed, desk.hub.clock())  # busy: no placement
        assert (builds, stale.rows) == ({RULE_ID: found}, 0)
        fresh = store.Changes(read={build: 1})
        assert fresh.claim(connection, build)
        assert fresh.claim(connection, build)  # its own once claimed
        assert store.Changes().claim(connection, BUILD_OF_VERSION)  # a build the pass created


def test_an_unanswered_step_is_ordered_again_at_the_next_poll(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    with records(executor, *BOTH) as connection:
        _decide(desk, connection, {RULE_ID: store.Read(HEAD)})
        [order] = store.executor_orders(connection, UUID(executor.id))
        now, me = desk.hub.clock(), UUID(executor.id)

        def unreachable() -> str:
            return str(
                store.step_report(
                    connection, me, order["build_id"], step="judge", outcome="unreachable", reason=None, now=now
                )["state"]
            )

        assert unreachable() == loop.JUDGE
        assert unreachable() == loop.JUDGE  # the same report again writes nothing
        [same] = store.executor_orders(connection, me)
        assert (same["step"], same["attempt"]) == ("judge", 0)  # the report alone orders nothing new
        changes = _decide(desk, connection, {})
        assert (changes.rows, changes.told) == (1, {executor.id})  # the poll orders attempt 1
        [again] = store.executor_orders(connection, me)
        assert (again["step"], again["attempt"]) == ("judge", 1)
        assert _decide(desk, connection, {}).rows == 0  # attempt 1 waits for its report
        for attempt in range(2, loop.MAX_RETRIES + 1):
            unreachable()
            _decide(desk, connection, {})
            assert store.executor_orders(connection, me)[0]["attempt"] == attempt
        assert unreachable() == loop.ERROR  # the report after the fifth repeat ends it
        reads = connection.execute(
            "SELECT detail FROM hub.audit WHERE action = 'central_build.read' ORDER BY seq"
        ).fetchall()
        assert [row[0]["head"] for row in reads] == [HEAD]


def test_the_build_loop_keeps_one_commit_of_one_image_once(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    other = "01a27e33-0000-7000-8000-0000000000e9"
    wired.append(item(rule_id=other, label="api-stg"))
    with records(executor, *BOTH) as connection:
        _decide(desk, connection, {RULE_ID: store.Read(HEAD), other: store.Read(HEAD)})
        states = sorted(build.state for build in store.newest(connection, [RULE_ID, other]).values())
        assert states == [loop.JUDGE, loop.WAITING]


def test_an_upload_without_its_archives_ends_and_the_rule_builds_its_next_head(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """The executor's `image_missing` of a build in `upload` (`agent_runner.central.builds`) ends it, so it keeps its
    rule from no newer head."""
    with records(executor, *BOTH) as connection:
        now, stuck = desk.hub.clock(), replace(_build_in(loop.UPLOAD, executor), device=executor.id, placements=1)
        _fixed_task(connection)
        store.append(connection, stuck, now)
        assert _decide(desk, connection, {RULE_ID: store.Read(NEWER)}).rows == 0  # it runs: the newer head waits
        answer = store.step_report(
            connection, UUID(executor.id), stuck.id, step="publish", outcome="error", reason="image_missing", now=now
        )
        assert answer == {"state": loop.ERROR}
        assert _decide(desk, connection, {RULE_ID: store.Read(NEWER)}).rows == 2
        built = store.newest(connection, [RULE_ID])[RULE_ID]
        assert (built.head, built.state) == (NEWER, loop.JUDGE)


# -- the switch `central_builds` (`store` module docstring, The switch) ------------------------------------------------


def _build_in(state: str, executor: Actor, *, rule_id: str = RULE_ID, number: int = 0) -> loop.Build:
    return loop.Build(
        f"01a27e33-0000-7000-8000-00000000d{number:03d}", rule_id, 1, "api-beta", "example-org/api", HEAD, state,
        executor=None if state == loop.WAITING else executor.id,
    )  # fmt: skip


def test_an_unfinished_build_is_found_by_the_newest_row_of_its_rule_through_the_index(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """Off, only a running build counts; on, a waiting one too; a removed rule's build counts as well. The one
    statement on the builds reads the index of the rule, whatever the history holds; the plan of the read of the rules
    before it: `test_seams.py`."""
    with records(executor) as connection:
        assert not store.unfinished(connection, ordering=True)  # a rule without a build
        for removed in (False, True):
            wired[:] = [item(removed=removed)]
            for number, state in enumerate(loop.STATES):
                store.append(connection, _build_in(state, executor, number=number), desk.hub.clock())
                assert store.unfinished(connection, ordering=False) == (state in loop.RUNNING), state
                assert store.unfinished(connection, ordering=True) == (state not in loop.ENDED), state
        wired[:] = []
        assert not store.unfinished(connection, ordering=True)  # no rule at all
        for setting in ("enable_seqscan", "enable_bitmapscan"):  # the table of this test is small
            connection.execute(f"SET LOCAL {setting} = off")
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN {store.NEWEST}", ([RULE_ID],)).fetchall())
        assert "Index Scan using central_build_rule on central_build" in plan, plan
        assert "Sort" not in plan, plan


def test_a_pass_that_orders_nothing_leaves_a_waiting_build_beside_a_running_one(
    desk: Desk, executor: Actor, wired: list[dict[str, Any]], records: Any
) -> None:
    """`decide` without `ordering`: the running build is decided, the waiting one stays, though the executor that
    holds its records serves; the next pass with `ordering` starts it."""
    other = "01a27e33-0000-7000-8000-0000000000f1"
    wired.append(item(rule_id=other, label="api-other"))
    with records(executor, *BOTH) as connection:
        now = desk.hub.clock()
        running = replace(_build_in(loop.JUDGE, executor), reason=loop.UNREACHABLE)
        store.append(connection, running, now)
        waiting = replace(_build_in(loop.WAITING, executor, rule_id=other, number=1), head=NEWER)
        store.append(connection, waiting, now)
        changes = store.decide(connection, root_public(), {}, now, ONLINE_SECONDS, ordering=False)
        kept = store.newest(connection, [RULE_ID, other])
        assert (changes.rows, kept[RULE_ID].retries, kept[other]) == (1, 1, waiting)
        assert store.decide(connection, root_public(), {}, now, ONLINE_SECONDS).rows == 1
        assert store.newest(connection, [other])[other].state == loop.JUDGE
