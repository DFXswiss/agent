"""U-HUB-release-rollout: what a production rollout does to the runner devices (`agent-hub release`, ADR-075
addendum 12; `agent_hub.release.rollout`, `agent_hub.release.cli`).

A release request closes a device and opens only what it closed itself; a person's close wins, before and during the
rollout; every repeat writes nothing; the audit names the platform and the request, never a person; `runs` proves only
the commit of a runner that is connected now; the central executor's host is no device of a rollout."""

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
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.release import cli, rollout
from agent_hub.scheduler import load
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_device_pause import close, open_again
from tests.platform.hub.monitoring.test_fleet import admin, read
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER_COMMIT = "fedcba9876543210fedcba9876543210fedcba98"
REQUEST = "4b7a1c0de2f39586a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0"
OTHER_REQUEST = "ab" * 32
UNKNOWN = "The hub knows no such runner device.\n"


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
    _set_env(monkeypatch, hub_environ(migrated_db))
    monkeypatch.setattr(cli, "CLOCK", [watch.now])
    return Operator(capsys)


def shown(watch: Watch, device: str) -> dict[str, Any]:
    found = {item["device_id"]: item for item in read(admin(watch))["devices"]}
    return dict(found[device])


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
    assert audit_rows(watch.desk, "device.pause")[1:] == [("user", UUID(person.id), device, {})]
    assert close(person, device)["changed"] is False
    assert operator("reopen", device, COMMIT, REQUEST)[0] == 0
    assert shown(watch, device)["pause"] == pause


def test_a_person_opens_a_device_a_release_closed(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    operator("pause", device, COMMIT, REQUEST)
    assert open_again(admin(watch), device) == {"device_id": device, "changed": True, "pause": None}
    assert operator("reopen", device, COMMIT, REQUEST) == (0, "The device is open already.\n")


def test_a_release_leaves_the_pause_of_another_request(watch: Watch, operator: Operator) -> None:
    device = watch.desk.scene.device.id
    operator("pause", device, COMMIT, REQUEST)
    before = "The device was closed by another release request before and stays so after this release.\n"
    assert operator("pause", device, OTHER_COMMIT, OTHER_REQUEST) == (0, before)
    stays = "The device stays closed because another release request closed it.\n"
    assert operator("reopen", device, OTHER_COMMIT, OTHER_REQUEST) == (0, stays)
    assert shown(watch, device)["pause"]["release"] == REQUEST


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
    assert operator("runs", device.id, COMMIT) == (1, "The runner of the device names no release commit.\n")
    desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", OTHER_COMMIT, device.id)
    assert operator("runs", device.id, COMMIT) == (1, "The device runs the release fedcba987654.\n")
    desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", COMMIT, device.id)
    done = (0, "The device is connected and runs this release.\n")
    assert operator("runs", device.id, COMMIT) == done
    operator("pause", device.id, COMMIT, REQUEST)
    assert operator("runs", device.id, COMMIT) == done  # a closed device proves its release as well
    away = (1, "The device is not connected to the hub.\n")
    desk.online(device, seen=watch.now() - timedelta(minutes=10))
    assert operator("runs", device.id, COMMIT) == away
    desk.online(device)
    desk.offline(device)
    assert operator("runs", device.id, COMMIT) == away
    never = watch.world.device().id
    assert operator("runs", never, COMMIT) == away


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
        "runner_commit": COMMIT,
        "pause": overview["pause"],
    }
    assert overview["runner_commit"] == COMMIT
    other = watch.desk.scene.other_device.id
    assert (listed[other]["runner_commit"], listed[other]["pause"]) == (None, None)
    assert shown(watch, other)["runner_commit"] is None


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
