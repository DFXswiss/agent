"""U-HUB-release-rollout: what a production rollout does to the runner devices (`agent-hub release`, ADR-075
addendum 12; `agent_hub.release.rollout`, `agent_hub.release.cli`).

A release request closes a device and opens only what is closed for itself; a person's close wins, before and during the
rollout; a newer request takes over the pause of an older one, never the other way round, and none where the hub cannot
prove the order; every repeat writes nothing; the audit names the platform and the request, never a person, and the
request a person replaced; what a change overwrites is kept (rule E-66); `runs` proves only the commit of a runner that
is connected now and names the time it connected; an organization's device and the central executor's host are
no devices of a rollout."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import cli as hub_cli
from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.ops import COLLECT_JOB
from agent_hub.platform import fleet_store
from agent_hub.release import cli, rollout
from agent_hub.scheduler import load
from agent_hub.stream import presence
from agent_hub.stream.bus import STREAM_CHANNEL, decode
from agent_hub.stream.publish import JOB_WAKE
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_device_pause import close, open_again
from tests.platform.hub.monitoring.test_fleet import admin, read, settled
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER_COMMIT = "fedcba9876543210fedcba9876543210fedcba98"
REQUEST = "4b7a1c0de2f39586a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0"
OTHER_REQUEST = "ab" * 32
UNKNOWN = "The hub knows no such runner device.\n"
FOREIGN = "The device belongs to an organization, so no rollout of the platform touches it.\n"
TAKEN = "The device was closed by an older release request and is closed for this release now.\n"
OTHERS = "The device stays closed because another release request closed it.\n"
OPENED = "The device is open for new sessions again.\n"
UNPROVEN = (
    "Another release request closed the device and the hub cannot prove which of the two is newer, so it stays closed"
    " for that one.\n"
)


def _set_env(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    for name in [name for name in os.environ if name.startswith("AGENT_HUB_") and "TEST" not in name]:
        monkeypatch.delenv(name)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


class Operator:
    """The operator's shell on the hub's host: each call is a process of its own for the database."""

    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys = capsys

    def __call__(self, *arguments: str) -> tuple[int, str]:
        self.capsys.readouterr()
        code = hub_cli.main(["release", *arguments])
        return code, self.capsys.readouterr().out


@pytest.fixture
def operator(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Operator:
    # the scene's devices are the platform's here: a rollout touches no other
    scene = watch.desk.scene
    for device in (scene.device.id, scene.other_device.id):
        watch.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", device)
    _set_env(monkeypatch, hub_environ(migrated_db))
    monkeypatch.setattr(cli, "CLOCK", [watch.now])
    return Operator(capsys)


def shown(watch: Watch, device: str) -> dict[str, Any]:
    found = {item["device_id"]: item for item in read(admin(watch))["devices"]}
    return dict(found[device])


def issued(desk: Desk, request: str, *, minutes: int) -> None:
    """The hub holds the release request, its text issued `minutes` after now."""
    desk.execute(
        "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
        " proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)"
        " SELECT v.id, %s, v.id, v.id, 1, v.sha, v.sha, v.sha, v.id, 1, 'x', 'y', v.at, v.at, 'void', 'expired', v.id,"
        " v.at, v.at FROM (SELECT %s::uuid AS id, %s::text AS sha, %s::timestamptz AS at) v",
        request,
        new_id(),
        COMMIT,
        desk.hub.clock() + timedelta(minutes=minutes),
    )


def connected_at(desk: Desk, device: str) -> str:
    """When the device's newest connection began, as the hub stores it."""
    return format_time(desk.rows("SELECT connected_at FROM hub.device_presence WHERE device_id = %s", device)[0][0])


def in_order(desk: Desk) -> None:
    """The hub holds both release requests, `OTHER_REQUEST` the newer one."""
    issued(desk, REQUEST, minutes=-10)
    issued(desk, OTHER_REQUEST, minutes=-5)


def test_a_release_closes_a_device_and_opens_it_again(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    at = format_time(watch.now())
    assert operator("pause", device, COMMIT, REQUEST) == (0, "The device is closed for new sessions.\n")
    pause = {"at": at, "by": None, "reason": "Production release 0123456789ab", "release": REQUEST}
    assert shown(watch, device)["pause"] == pause
    assert operator("pause", device, COMMIT, REQUEST) == (0, "The device is closed for this release already.\n")
    with watch.hub.pool.connection() as connection:
        candidates = load.candidates(connection, watch.desk.wg, watch.now(), 30)
    assert {item.device_id: item.online for item in candidates}[device] is False
    detail = {"release": REQUEST, "commit": COMMIT}
    assert audit_rows(watch.desk, "device.pause") == [("hub", None, device, detail)]
    assert operator("reopen", device, COMMIT, REQUEST) == (0, "The device is open for new sessions again.\n")
    assert operator("reopen", device, COMMIT, REQUEST) == (0, "The device is open already.\n")
    assert shown(watch, device)["pause"] is None
    assert audit_rows(watch.desk, "device.resume") == [("hub", None, device, {"since": at, **detail})]
    assert len(audit_rows(watch.desk, "device.pause")) == 1


def test_the_overview_shows_the_pause_of_a_release_at_once(
    watch: Watch, operator: Operator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4444: the command lays its pause and its reopening over the stored answer, so the next read has them
    without a build and none is refused."""
    device = watch.desk.scene.device.id
    reader = admin(watch)
    paused = read(reader)["summary"]["paused"]
    settled(reader)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
    for command, more in (("pause", 1), ("reopen", 0)):
        assert operator(command, device, COMMIT, REQUEST)[0] == 0
        response = reader.browser.get("/v1/platform/fleet")
        assert response.status_code == 200, response.text
        found = response.json()
        [row] = [item for item in found["devices"] if item["device_id"] == device]
        assert (row["pause"] is not None, found["summary"]["paused"]) == (more == 1, paused + more)


def test_a_device_a_person_closed_before_stays_closed(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    pause = close(admin(watch), device)["pause"]
    before = "The device was closed by a platform operator before and stays so after this release.\n"
    assert operator("pause", device, COMMIT, REQUEST) == (0, before)
    stays = "The device stays closed because a platform operator closed it.\n"
    assert operator("reopen", device, COMMIT, REQUEST) == (0, stays)
    assert shown(watch, device)["pause"] == pause
    assert len(audit_rows(watch.desk, "device.pause")) == 1
    assert audit_rows(watch.desk, "device.resume") == []


def test_a_person_takes_over_the_pause_of_a_release(watch: Watch, operator: Operator) -> None:
    """Closing it during the rollout: closed since then, now by the person, and the rollout does not open it."""
    device = watch.desk.scene.device.id
    at = format_time(watch.now())
    operator("pause", device, COMMIT, REQUEST)
    watch.hub.clock.advance(seconds=5)
    person = admin(watch)
    taken = close(person, device, "Broken fan")
    pause = {"at": at, "by": person.id, "reason": "Broken fan"}
    assert taken == {"device_id": device, "changed": True, "pause": pause}
    # the audit names the release request the person replaced: the history of the row alone knew it before
    assert audit_rows(watch.desk, "device.pause")[1:] == [("user", UUID(person.id), device, {"replaced": REQUEST})]
    assert close(person, device)["changed"] is False
    assert len(audit_rows(watch.desk, "device.pause")) == 2
    assert operator("reopen", device, COMMIT, REQUEST)[0] == 0
    assert shown(watch, device)["pause"] == pause


def test_a_person_opens_a_device_a_release_closed(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    operator("pause", device, COMMIT, REQUEST)
    assert open_again(admin(watch), device) == {"device_id": device, "changed": True, "pause": None}
    assert operator("reopen", device, COMMIT, REQUEST) == (0, "The device is open already.\n")


@pytest.mark.parametrize("older_first", [True, False])
def test_a_newer_request_takes_the_pause_over(watch: Watch, operator: Operator, older_first: bool) -> None:
    """Whichever of the two reopens first: the older one never opens the device again, the newer one does."""
    device = watch.desk.scene.device.id
    in_order(watch.desk)
    at = format_time(watch.now())
    operator("pause", device, COMMIT, REQUEST)
    watch.hub.clock.advance(seconds=5)
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST) == (0, TAKEN)
    pause = {"at": at, "by": None, "reason": "Production release fedcba987654", "release": OTHER_REQUEST}
    assert shown(watch, device)["pause"] == pause
    newer = {"release": OTHER_REQUEST, "commit": OTHER_COMMIT}
    assert audit_rows(watch.desk, "device.pause")[1:] == [("hub", None, device, newer)]
    if older_first:
        assert operator("reopen", device, COMMIT, REQUEST) == (0, OTHERS)
        assert shown(watch, device)["pause"] == pause
    assert operator("reopen", device, OTHER_COMMIT, OTHER_REQUEST) == (0, OPENED)
    if not older_first:
        assert operator("reopen", device, COMMIT, REQUEST) == (0, "The device is open already.\n")
    assert shown(watch, device)["pause"] is None
    assert audit_rows(watch.desk, "device.resume") == [("hub", None, device, {"since": at, **newer})]


def test_an_older_request_never_takes_the_pause_back(watch: Watch, operator: Operator) -> None:
    """The time their texts were issued decides, not the order of the calls."""
    device = watch.desk.scene.device.id
    in_order(watch.desk)
    operator("pause", device, COMMIT, REQUEST)
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST) == (0, TAKEN)
    newer = "The device was closed by a newer release request before and stays so after this release.\n"
    assert operator("pause", device, COMMIT, REQUEST) == (0, newer)
    assert operator("reopen", device, COMMIT, REQUEST) == (0, OTHERS)
    assert shown(watch, device)["pause"]["release"] == OTHER_REQUEST
    assert len(audit_rows(watch.desk, "device.pause")) == 2
    assert operator("reopen", device, OTHER_COMMIT, OTHER_REQUEST) == (0, OPENED)


@pytest.mark.parametrize(
    "held", [{}, {REQUEST: -10}, {OTHER_REQUEST: -5}, {REQUEST: -5, OTHER_REQUEST: -5}], ids=["none", "a", "b", "same"]
)
def test_an_order_the_hub_cannot_prove_is_refused(watch: Watch, operator: Operator, held: dict[str, int]) -> None:
    """Without both requests at the hub, or with one time for both, no request takes the pause of another: the device
    stays closed for the first one, whose late repeat and reopening go on as before, and nothing is written."""
    device = watch.desk.scene.device.id
    for request, minutes in held.items():
        issued(watch.desk, request, minutes=minutes)
    operator("pause", device, COMMIT, REQUEST)
    pause = shown(watch, device)["pause"]
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST) == (cli.EXIT_NOT_DONE, UNPROVEN)
    assert operator("reopen", device, OTHER_COMMIT, OTHER_REQUEST) == (0, OTHERS)
    assert operator("pause", device, COMMIT, REQUEST) == (0, "The device is closed for this release already.\n")
    assert shown(watch, device)["pause"] == pause
    assert len(audit_rows(watch.desk, "device.pause")) == 1
    assert operator("reopen", device, COMMIT, REQUEST) == (0, OPENED)
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST)[0] == 0
    assert shown(watch, device)["pause"]["release"] == OTHER_REQUEST


def test_no_request_takes_over_the_pause_of_a_person(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    operator("pause", device, COMMIT, REQUEST)
    pause = close(admin(watch), device, "Broken fan")["pause"]
    before = "The device was closed by a platform operator before and stays so after this release.\n"
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST) == (0, before)
    for commit, request in ((COMMIT, REQUEST), (OTHER_COMMIT, OTHER_REQUEST)):
        assert operator("reopen", device, commit, request)[0] == 0
    assert shown(watch, device)["pause"] == pause


def test_the_history_keeps_every_request_a_change_overwrites(watch: Watch, operator: Operator) -> None:
    """Rule E-66: the request a newer one, a person or a reopening replaces, and the commit of the runner before, for a
    device of the platform and for an organization's (each has its own trigger)."""
    desk = watch.desk
    device, own = desk.scene.device.id, watch.own.id
    in_order(desk)
    operator("pause", device, COMMIT, REQUEST)
    operator("pause", device, OTHER_COMMIT, OTHER_REQUEST)
    operator("reopen", device, OTHER_COMMIT, OTHER_REQUEST)
    operator("pause", device, COMMIT, REQUEST)
    close(admin(watch), device)
    kept = (
        "SELECT old_values ->> %s FROM hub.row_history WHERE table_name = 'device' AND row_key ->> 'id' = %s"
        " AND old_values ->> %s IS NOT NULL ORDER BY changed_at, id"
    )
    released = desk.rows(kept, "placement_paused_release", device, "placement_paused_release")
    assert released == [(REQUEST,), (OTHER_REQUEST,), (REQUEST,)]
    for changed in (device, own):
        for commit in (COMMIT, OTHER_COMMIT):
            desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", commit, changed)
        assert desk.rows(kept, "runner_commit", changed, "runner_commit") == [(COMMIT,)]


def test_a_rollout_never_touches_the_device_of_an_organization(watch: Watch, operator: Operator) -> None:
    """Exit 1 with its own sentence for each command, also for one that is closed and runs the release; not listed."""
    device = watch.own.id
    watch.desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", COMMIT, device)
    assert operator("pause", device, COMMIT, REQUEST) == (cli.EXIT_NOT_DONE, FOREIGN)
    assert shown(watch, device)["pause"] is None
    pause = close(admin(watch), device)["pause"]
    assert operator("reopen", device, COMMIT, REQUEST) == (cli.EXIT_NOT_DONE, FOREIGN)
    assert operator("runs", device, COMMIT) == (cli.EXIT_NOT_DONE, FOREIGN)
    assert shown(watch, device)["pause"] == pause
    listed = json.loads(operator("devices")[1])["devices"]
    assert {item["kind"] for item in listed} == {"platform"}
    assert device not in {item["device_id"] for item in listed}


def test_only_a_known_runner_device_is_closed(watch: Watch, operator: Operator) -> None:
    """An unknown and a removed device and the central executor's host: nothing is done and exit 1 says so."""
    removed, executor = watch.world.device().id, watch.world.device("platform").id
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", removed)
    watch.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", CENTRAL_HOST, executor
    )
    for device in (new_id(), removed, executor):
        assert operator("pause", device, COMMIT, REQUEST) == (cli.EXIT_NOT_DONE, UNKNOWN)
        assert operator("reopen", device, COMMIT, REQUEST) == (cli.EXIT_NOT_DONE, UNKNOWN)
        assert operator("runs", device, COMMIT) == (cli.EXIT_NOT_DONE, UNKNOWN)
    listed = {item["device_id"] for item in json.loads(operator("devices")[1])["devices"]}
    assert listed.isdisjoint({removed, executor})
    assert watch.desk.scene.device.id in listed
    assert audit_rows(watch.desk, "device.pause") == []


def test_runs_proves_the_release_of_a_connected_runner(watch: Watch, operator: Operator) -> None:
    desk = watch.desk
    device = desk.scene.device
    since = f" Connected since {connected_at(desk, device.id)}.\n"
    assert operator("runs", device.id, COMMIT) == (1, "The runner of the device names no release commit." + since)
    desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", OTHER_COMMIT, device.id)
    assert operator("runs", device.id, COMMIT) == (1, "The device runs the release fedcba987654." + since)
    desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", COMMIT, device.id)
    done = (0, "The device is connected and runs this release." + since)
    assert operator("runs", device.id, COMMIT) == done
    operator("pause", device.id, COMMIT, REQUEST)
    assert operator("runs", device.id, COMMIT) == done  # a closed device proves its release as well
    away = (1, "The device is not connected to the hub.\n")
    desk.online(device, seen=watch.now() - timedelta(minutes=10))
    assert operator("runs", device.id, COMMIT) == away
    desk.online(device)
    desk.offline(device)
    assert operator("runs", device.id, COMMIT) == away
    never = watch.world.device("platform").id
    assert operator("runs", never, COMMIT) == away


def test_runs_tells_a_connection_after_a_restart_from_the_one_before(watch: Watch, operator: Operator) -> None:
    """A restart on the release that ran before: the runner that vanished without closing its connection still counts
    within the online window, with the time of its old connection; the new connection names its own."""
    desk = watch.desk
    device = desk.scene.device.id
    runner = runner_version.Reported(None, COMMIT)

    def connect() -> str:
        with watch.hub.pool.connection() as connection:
            assert presence.connect(connection, UUID(device), "test", watch.now(), 30, runner=runner) is not None
        return format_time(watch.now())

    def listed() -> dict[str, Any]:
        found = {item["device_id"]: item for item in json.loads(operator("devices")[1])["devices"]}
        return dict(found[device])

    line = "The device is connected and runs this release. Connected since {}.\n"
    before = connect()
    watch.hub.clock.advance(seconds=10)
    assert operator("runs", device, COMMIT) == (0, line.format(before))
    assert (listed()["online"], listed()["connected_at"]) == (True, before)
    after = connect()
    assert after > before
    assert operator("runs", device, COMMIT) == (0, line.format(after))
    assert listed()["connected_at"] == after


def test_devices_and_the_overview_show_the_release_of_each_device(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    watch.desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", COMMIT, device)
    operator("pause", device, COMMIT, REQUEST)
    code, out = operator("devices")
    assert (code, out.count("\n")) == (0, 1)
    listed = {item["device_id"]: item for item in json.loads(out)["devices"]}
    overview = shown(watch, device)
    assert listed[device] == {
        "device_id": device,
        "kind": overview["kind"],
        "state": "active",
        "online": True,
        "connected_at": connected_at(watch.desk, device),
        "runner_commit": COMMIT,
        "pause": overview["pause"],
    }
    never = watch.world.device("platform").id
    again = {item["device_id"]: item for item in json.loads(operator("devices")[1])["devices"]}
    assert (again[never]["online"], again[never]["connected_at"]) == (False, None)
    assert overview["runner_commit"] == COMMIT
    other = watch.desk.scene.other_device.id
    assert (listed[other]["runner_commit"], listed[other]["pause"]) == (None, None)
    assert shown(watch, other)["runner_commit"] is None


def test_each_change_wakes_the_operations_page(watch: Watch, operator: Operator, migrated_db: HubDatabase) -> None:
    """The commands run outside the hub's process: a pause and a reopening tell every hub process with their commit
    (ADR-4753), a call that changes nothing tells nobody."""
    device = watch.desk.scene.device.id
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as listener:
        listener.execute(f"LISTEN {STREAM_CHANNEL}")
        for command in ("pause", "pause", "reopen", "reopen"):
            assert operator(command, device, COMMIT, REQUEST)[0] == 0
        found = [decode(notice.payload).item for notice in listener.notifies(timeout=1)]
    assert [(item.frame, item.data) for item in found] == [(JOB_WAKE, {"job": COLLECT_JOB})] * 2


@pytest.mark.parametrize(
    ("arguments", "text"),
    [
        (("pause", "studio-1", COMMIT, REQUEST), "expected a UUIDv7"),
        (("runs", new_id(), "main"), "expected 40 lower-case hex"),
        (("reopen", new_id(), COMMIT, "170"), "expected 64 lower-case hex"),
    ],
)
def test_bad_arguments_are_usage_errors(
    arguments: tuple[str, ...], text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        hub_cli.main(["release", *arguments])
    assert caught.value.code == cli.EXIT_USAGE
    assert text in capsys.readouterr().err


def test_a_configuration_error_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_env(monkeypatch, hub_environ(AGENT_HUB_SIGNING_KEY="secret-value"))
    assert hub_cli.main(["release", "devices"]) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert "AGENT_HUB_SIGNING_KEY" in err
    assert "secret-value" not in err


def test_an_unreachable_database(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    unreachable = "postgresql://writer:" + "0" * 64 + "@127.0.0.1:9/hub?sslmode=disable"
    _set_env(monkeypatch, hub_environ(AGENT_HUB_DATABASE=unreachable))
    monkeypatch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
    assert hub_cli.main(["release", "devices"]) == cli.EXIT_UNAVAILABLE
    assert capsys.readouterr().err == "agent-hub: the hub database is not reachable\n"


def test_an_unexpected_error_is_never_an_answer(
    operator: Operator, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A defect has an exit code of its own: Python's own exit 1 would say that the device is not ready."""

    def broken(*_arguments: Any) -> rollout.Outcome:
        raise RuntimeError("secret address")

    monkeypatch.setattr(rollout, "runs", broken)
    capsys.readouterr()
    assert hub_cli.main(["release", "runs", new_id(), COMMIT]) == cli.EXIT_DEFECT
    assert cli.EXIT_DEFECT not in {0, cli.EXIT_NOT_DONE, cli.EXIT_USAGE, cli.EXIT_UNAVAILABLE}
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == ("", "agent-hub: unexpected error (RuntimeError)\n")


def test_a_refused_statement_changes_nothing(
    watch: Watch, operator: Operator, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pause and its audit row are one transaction: a lost connection before its end leaves the device open."""
    device = watch.desk.scene.device.id
    close_device = rollout.pause

    def lost(*arguments: Any) -> rollout.Outcome:
        close_device(*arguments)
        raise psycopg.OperationalError("secret address")

    monkeypatch.setattr(rollout, "pause", lost)
    assert hub_cli.main(["release", "pause", device, COMMIT, REQUEST]) == cli.EXIT_UNAVAILABLE
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == ("", "agent-hub: the hub database refused the work (OperationalError)\n")
    assert shown(watch, device)["pause"] is None
    assert audit_rows(watch.desk, "device.pause") == []
