"""U-HUB-device-api (state, ADR-1191): `GET /v1/device/state` reads its records as sets - the number of its statements
is the same for a device of one organization and of many (V1 of `docs/platform/hub-call-inventory.md`: it was 105
statements with one organization and 182 with twelve) - and answers what the reads of one record at a time answered.

Each set read is held to the function it replaces on the same rows (`varied_state.Varied`): the functions other routes
still call one record at a time, and the former statements of those that are gone."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.agents import orchestrator
from agent_hub.central import store as central
from agent_hub.credentials import eligibility, notices
from agent_hub.db import kept
from agent_hub.http import timing
from agent_hub.macbooking import store as bookings
from agent_hub.orgs import logs
from agent_hub.platformkey import store as platformkey
from agent_hub.profiles import model
from agent_hub.profiles import store as profiles
from agent_hub.requests import store as requests
from agent_hub.scheduler import load
from agent_hub.subscriptions import accounts, shared
from tests.platform.hub.device.varied_state import Varied
from tests.platform.hub.orgs.support import World

ONLINE_SECONDS = 60
MOST = 85
"""The most statements a request may take, its signature check and its transaction included: 80 for a central executor
and 71 for a runner device on 2026-12-25."""


@pytest.fixture
def varied(world: World) -> Varied:
    return Varied(world)


def _statements(varied: Varied, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """The statements of one request of every device, without the pool's resets between two borrowers: their number
    follows which connection the request got."""
    seen: list[str] = []
    done = timing.statement_done

    def record(query: Any, seconds: float, **options: Any) -> None:
        owner = timing.CURRENT.get()
        if owner is not None and owner.name.endswith("/v1/device/state"):  # never a job's beside the request
            seen.append(timing.query_text(query))
        done(query, seconds, **options)

    found = {}
    with monkeypatch.context() as patch:
        patch.setattr(timing, "statement_done", record)
        for name, device in varied.devices.items():
            seen.clear()
            varied.state(device)
            found[name] = [text for text in seen if not text.startswith("RESET ALL")]
    return found


def test_the_number_of_statements_is_the_same_for_one_organization_and_for_many(
    varied: Varied, monkeypatch: pytest.MonkeyPatch
) -> None:
    varied.grow(1)
    _statements(varied, monkeypatch)  # the first request closes the bookings that passed, once each
    few = _statements(varied, monkeypatch)
    listed = len(varied.state(varied.runner)["sessions"])
    varied.grow(4)
    _statements(varied, monkeypatch)
    many = _statements(varied, monkeypatch)
    assert len(varied.state(varied.runner)["sessions"]) == 5 * listed
    for name in few:
        assert many[name] == few[name], name  # the same statements in the same order
        assert 0 < len(many[name]) <= MOST, (name, len(many[name]))


def test_the_logs_no_request_read_yet_are_read_as_sets(varied: Varied, monkeypatch: pytest.MonkeyPatch) -> None:
    varied.grow(4)
    _statements(varied, monkeypatch)
    warm = _statements(varied, monkeypatch)["runner device"]
    logs.ORG_LOGS.clear()  # as after a start of the hub
    monkeypatch.setattr(Varied, "devices", {"runner device": varied.runner})
    cold = _statements(varied, monkeypatch)["runner device"]
    # two for the four organizations of the device, two for the one that only a notice names
    assert len(cold) == len(warm) + 2 + 2
    with varied.connection() as connection:
        rows = logs.member_orgs(connection, varied.runner.id)
        platform = logs.platform_state(connection, varied.world.hub.config.platform_root_key)
        logs.ORG_LOGS.clear()
        together = logs.verified_logs(connection, rows, platform)
        logs.ORG_LOGS.clear()
        assert together == {row.id: logs.verified_log(connection, row, platform) for row in rows}
        assert len(together) == 4


def test_owners_and_requests_are_those_of_the_reads_of_one_record(varied: Varied) -> None:
    varied.grow(4)
    root, now = varied.world.hub.config.platform_root_key, varied.world.hub.clock()
    verdicts = set()
    for device in map(UUID, (item.id for item in varied.devices.values())):
        with varied.connection() as connection:
            noticed = [
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT owner_id FROM hub.credential_notice WHERE device_id = %s ORDER BY owner_id",
                    (device,),
                ).fetchall()
            ]
            holding = [str(owner) for owner in noticed if device in eligibility.holder_ids(connection, owner, root)]
            assert notices.owners_for(connection, device, root) == holding
            verdicts |= {("notice", str(owner) in holding) for owner in noticed}

            rows = [
                requests._row(record)
                for record in connection.execute(
                    f"SELECT {requests._COLUMNS} FROM hub.device_request WHERE device_id = %s ORDER BY created_at, id",
                    (device,),
                ).fetchall()
            ]
            served = [row for row in rows if requests.serves(connection, device, row, root)]
            assert requests.active_for_device(connection, device, now, root) == [
                {"request_id": str(row.id)} for row in served
            ]
            verdicts |= {(row.kind, row in served) for row in rows}

            users = [
                row[0]
                for row in connection.execute("SELECT id FROM hub.principal WHERE kind = 'user' ORDER BY id").fetchall()
            ]
            eligible = {user for user in users if eligibility.is_eligible(connection, device, user)}
            assert eligibility.eligible_users(connection, device) == eligible
            sealed = {user for user in users if device in platformkey.platform_holders(connection, user)}
            assert platformkey.platform_held(connection, device, users) == sealed
            verdicts |= {("eligible", user in eligible) for user in users} | {("sealed", bool(sealed))}

            duplicates = accounts.duplicate_owners(connection)
            verdicts |= {("duplicate", owner in eligible) for owner in duplicates}
    # every rule said yes and no, so no comparison above is of empty lists alone
    both = ("notice", "credential.check", "claude.login", "eligible", "sealed", "duplicate")
    assert verdicts >= {(name, verdict) for name in both for verdict in (True, False)}, verdicts
    assert ("vnc.open", False) in verdicts


def test_session_facts_choices_and_bookings_are_those_of_the_reads_of_one_record(varied: Varied) -> None:
    varied.grow(4)
    now = varied.world.hub.clock()
    with varied.connection() as connection:
        asked = [
            row[0]
            for row in connection.execute("SELECT id FROM hub.session WHERE orchestrator_at IS NOT NULL").fetchall()
        ]
        one_by_one = {
            session: (orchestrator.facts(connection, session), orchestrator._newest(connection, session))
            for session in asked
        }
        assert orchestrator._facts_and_newest(connection, asked) == one_by_one
        states = {None if newest is None else newest[3] for _facts, newest in one_by_one.values()}
        assert states == {None, "active", "revoked"}
        assert orchestrator._facts_and_newest(connection, []) == {}

        tasks = [row[0] for row in connection.execute("SELECT id FROM hub.task").fetchall()]
        pinned = {task for task in tasks if load.task_pin(connection, task) is not None}
        chosen = connection.execute("SELECT count(*) FROM hub.task WHERE placement_vm_id IS NOT NULL").fetchall()
        assert load.pinned_tasks(connection, tasks) == pinned
        assert len(pinned) == 2 * 4  # of the three choices per organization and device only the operator's counts
        assert chosen == [(3 * 2 * 4,)]
        assert load.pinned_tasks(connection, []) == set()

    with varied.connection() as connection:
        found = bookings.on_device(connection, UUID(varied.runner.id), now)
        live = [
            row[0]
            for row in connection.execute(
                "SELECT id FROM hub.mac_booking WHERE device_id = %s AND state IN ('pending', 'active')"
                " ORDER BY created_at, id",
                (varied.runner.id,),
            ).fetchall()
        ]
        # the one that passed was closed and is not listed
        assert connection.execute("SELECT count(*) FROM hub.mac_booking WHERE state = 'ended'").fetchall() == [(1,)]
        assert found == [
            (bookings.by_id(connection, booking), bookings.holder(connection, booking)) for booking in live
        ]
        assert {held is None for _booking, held in found} == {True, False}


FORMER_DEFINITIONS = (
    "SELECT scope, name, operations, reads, updated_at FROM hub.agent_profile"
    " WHERE (scope = 'org' AND scope_id = %s) OR (scope = 'wg' AND scope_id = %s) ORDER BY scope = 'wg', name"
)
"""What `agent_hub.profiles.store.definitions` ran for one workgroup."""


def test_the_profiles_of_many_workgroups_are_those_of_each(varied: Varied) -> None:
    varied.grow(4)
    workgroups = [(draft.id, draft.default_wg) for draft in varied.orgs] + [(varied.desk.org, varied.desk.wg)]
    with varied.connection() as connection:
        expected = {}
        for org, wg in workgroups:
            named = {
                name: profiles.Definition(model.SCOPE_BUILTIN, profile, None) for name, profile in model.BUILTIN.items()
            }
            for scope, name, operations, reads, at in connection.execute(FORMER_DEFINITIONS, (org, wg)).fetchall():
                named[name] = profiles.Definition(scope, model.Profile(name, frozenset(operations), reads), at)
            expected[wg] = named
        assert profiles.definitions_many(connection, workgroups) == expected
        assert profiles.definitions(connection, *workgroups[0]) == expected[workgroups[0][1]]
        assert profiles.definitions_many(connection, []) == {}
    first = expected[workgroups[0][1]]
    assert first["own"].scope == "wg"  # the workgroup's before the organization's
    assert first["development"].scope == "org"  # the organization's before the built-in one


def _former_functions(connection: Any, root: bytes, now: datetime) -> list[str]:
    """`agent_hub.central.store.functions` of a platform device as it read each function and each holder on its own."""
    valid = central.executors(connection, root)
    found = {
        name
        for name, feature in central.FEATURES.items()
        if name not in (central.SECRETS, central.RELAY) and central._announced(connection, valid, feature)
    }
    for function in (central.RELAY, central.SECRETS):
        serving = central.serving(connection, root, function)
        for device in central.online(connection, serving, now=now, online_seconds=ONLINE_SECONDS):
            rows = connection.execute(
                "SELECT DISTINCT s.kind FROM hub.central_secret s"
                " JOIN (SELECT id, max(version) AS version FROM hub.central_secret GROUP BY id) n"
                " ON n.id = s.id AND n.version = s.version WHERE s.device_id = %s AND s.kind = ANY(%s)",
                (device, list(central.PLATFORM_KEYS)),
            ).fetchall()
            if function == central.RELAY or {row[0] for row in rows} == set(central.PLATFORM_KEYS):
                found.add(function)
    return sorted(found)


def test_the_executors_are_those_of_the_reads_of_one_function(varied: Varied) -> None:
    root, now = varied.world.hub.config.platform_root_key, varied.world.hub.clock()
    second = UUID(varied.second.id)
    changes = (
        "SELECT 1",
        # its last heartbeat too old, no live connection, no announced relay, no announced feature at all
        f"UPDATE hub.device_presence SET last_heartbeat_at = last_heartbeat_at - interval '1 hour'"
        f" WHERE device_id = '{second}'",
        f"UPDATE hub.device_presence SET disconnected_at = now() WHERE device_id = '{second}'",
        f"UPDATE hub.device SET features = array_remove(features, 'central.relay') WHERE id = '{second}'",
        f"UPDATE hub.device SET features = '{{}}' WHERE id = '{second}'",
        f"UPDATE hub.device SET runner_version = 1 WHERE id = '{second}'",
        f"UPDATE hub.device SET state = 'decertified' WHERE id = '{second}'",
    )
    seen = set()
    for change in changes:
        with varied.connection() as connection:
            connection.execute(change)
            facts = central.executor_facts(connection, root)
            valid = central.executors(connection, root)
            assert list(facts) == valid
            assert [(item.device, item.seq, item.sig) for item in facts.values()] == [
                stored for stored in central._stored(connection) if stored[0] in valid
            ]
            for function in central.FEATURES:
                assert [device for device, item in facts.items() if item.takes(function)] == central.serving(
                    connection, root, function
                )
            online = central.online(connection, valid, now=now, online_seconds=ONLINE_SECONDS)
            assert [device for device, item in facts.items() if item.online(now, ONLINE_SECONDS)] == online
            seen.add((len(valid), len(central.serving(connection, root, central.RELAY)), len(online)))
            functions = central.functions(
                connection, UUID(varied.runner.id), root, now=now, online_seconds=ONLINE_SECONDS
            )
            assert functions == _former_functions(connection, root, now)
            assert central.SECRETS in functions  # the first executor holds both keys in their newest version
            connection.rollback()
    assert UUID(varied.former.id) not in valid  # stored, but its device's certification does not hold
    assert len(seen) >= 4, seen
    with varied.connection() as connection:  # one key is sealed anew for another device only
        connection.execute(
            "INSERT INTO hub.central_secret (id, version, device_id, kind, name, created_at, sealed, sig, stored_at)"
            " SELECT id, 3, device_id, kind, name, created_at, sealed, sig, stored_at FROM hub.central_secret"
            " WHERE device_id = %s AND version = (SELECT max(version) FROM hub.central_secret WHERE device_id = %s)",
            (second, second),
        )
        found = central.functions(connection, UUID(varied.runner.id), root, now=now, online_seconds=ONLINE_SECONDS)
        assert central.SECRETS not in found
        connection.rollback()


def test_the_releases_without_a_savepoint_are_the_same(varied: Varied) -> None:
    varied.grow(4)
    orgs = [draft.id for draft in varied.orgs]
    with varied.connection() as connection:
        platform = logs.platform_state(connection, varied.world.hub.config.platform_root_key)
        released = shared.released_in(connection, orgs, platform, kinds=shared.KINDS)
        assert released
        assert shared.released_in(connection, orgs, platform, kinds=shared.KINDS, jit_off=True) == released


def test_a_read_is_kept_only_inside_the_snapshot_of_its_connection() -> None:
    connection, other = object(), object()
    reads: list[int] = []

    def read() -> int:
        reads.append(1)
        return len(reads)

    assert [kept.once(connection, "key", read) for _ in range(2)] == [1, 2]
    with kept.snapshot(connection):
        assert [kept.once(connection, "key", read) for _ in range(2)] == [3, 3]
        assert kept.once(connection, "another", read) == 4
        assert kept.once(other, "key", read) == 5  # another connection reads for itself
        with pytest.raises(ZeroDivisionError):
            kept.once(connection, "failed", lambda: 1 // 0)
        assert kept.once(connection, "failed", read) == 6
        with kept.snapshot(connection):
            assert kept.once(connection, "key", read) == 7
        assert kept.once(connection, "key", read) == 3
    assert kept.once(connection, "key", read) == 8


def test_no_owner_and_no_organization_takes_no_statement(varied: Varied) -> None:
    root = varied.world.hub.config.platform_root_key
    unknown = uuid4()
    with varied.connection() as connection:
        assert eligibility.owners_held(connection, UUID(varied.runner.id), [unknown], root) == set()
        assert logs.org_rows(connection, [unknown]) == []

    class Refusing:
        def execute(self, *_args: object, **_options: object) -> None:
            raise AssertionError("no statement is needed")

    refusing: Any = Refusing()
    assert eligibility.owners_held(refusing, UUID(varied.runner.id), [], root) == set()
    assert logs.org_rows(refusing, []) == []
    assert logs.verified_logs(refusing, [], None) == {}
