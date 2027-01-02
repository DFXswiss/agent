"""The device state's `decisions` (ADR-820, rule E-76, work package WP-00; `agent_hub.device.decisions`): the former
device settings, stored per field as the platform default, a default per device kind and an override per device, sent in
the form of the contract; the maximum per request (ADR-1191) is judged by the measurement of the response times, no test
(ADR-3753)."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import vm_size
from agent_hub.agents import session_decisions
from agent_hub.config import parse_model_catalog
from agent_hub.device import decisions
from agent_hub.models import decisions as model_decisions
from agent_hub.registry import DECISION_FIELDS, OPERATION_DECISION_FIELDS, SESSION_DECISION_FIELDS, RegistryError
from agent_hub.vmswitch import decisions as vmswitch_decisions
from tests.platform.hub.conftest import HubDatabase, contracts_registry
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.device.test_state import PLATFORM_DECISIONS
from tests.platform.hub.measured import measured
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import V7
from tests.platform.hub.tasks.support import Desk

REPO_ROOT = Path(__file__).resolve().parents[4]


def _whole(fleet: Fleet, device: str) -> dict[str, Any]:
    """The device state of `device`, checked against its contract."""
    response = fleet.client(_ACTORS[device]).get("/v1/device/state")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    contracts_registry().validate("api/device-state.response.json", found)
    return found


_ACTORS: dict[str, Any] = {}
"""The enrolled devices of a test by ID (their signing keys)."""


def _state(fleet: Fleet, device: str) -> dict[str, Any]:
    response = fleet.client(_ACTORS[device]).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json()["decisions"])


def _platform(fleet: Fleet) -> str:
    device, _ = fleet.platform_device()
    _ACTORS[device.id] = device
    return str(device.id)


def _write(fleet: Fleet, field: str, value: object, **scope: Any) -> None:
    with fleet.hub.pool.connection() as connection, connection.transaction():
        decisions.write(connection, field, value, now=fleet.hub.clock(), **scope)


def test_a_platform_device_gets_the_seeded_defaults_in_the_form_of_the_contract(fleet: Fleet) -> None:
    device = _platform(fleet)
    assert _whole(fleet, device)["decisions"] == PLATFORM_DECISIONS


def test_vm_size_follows_the_class_of_the_device(fleet: Fleet) -> None:
    """The cores stored; RAM and disk of that size in the device's class; none without a class (the hub places no new
    VM there either) and none for cores the class does not offer."""
    device = _platform(fleet)
    assert "vm_size" not in _state(fleet, device)
    fleet.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_size.SOLD, device)
    expected = {"cpus": 4, "memory_mib": vm_size.memory_mib(4, vm_size.SOLD), "disk_gib": vm_size.disk_gib(4)}
    assert _whole(fleet, device)["decisions"]["vm_size"] == expected
    # a stored size the class does not offer (the device's class changed after the override) is left out
    missing = next(cpus for cpus in range(1, 17) if cpus not in vm_size.CLASSES[vm_size.SOLD].cpus)
    fleet.execute(
        "INSERT INTO hub.device_decision (id, device_id, field, value, updated_at)"
        " VALUES (gen_random_uuid(), %s, 'vm_size.cpus', to_jsonb(%s::int), now())",
        device,
        missing,
    )
    assert "vm_size" not in _state(fleet, device)


def test_a_size_leaf_takes_only_a_size_of_the_class_table(fleet: Fleet) -> None:
    """Rule E-84 (Review 1 of #1966): `vm_size.cpus` and `workvm.max_size` take a size the device's class offers for a
    device override and a size every class offers for a platform or kind default; 3 cores are never stored."""
    device = UUID(_platform(fleet))
    everywhere = sorted(set.intersection(*(set(entry.cpus) for entry in vm_size.CLASSES.values())))
    only_some = sorted({cpus for entry in vm_size.CLASSES.values() for cpus in entry.cpus} - set(everywhere))
    scopes: list[dict[str, Any]] = [{}, {"kind": "org"}, {"device_id": device}]  # the device has no class yet
    for field in decisions.SIZE_LEAVES:
        for scope in scopes:
            with pytest.raises(decisions.DecisionSizeInvalid, match="cores not offered"):
                _write(fleet, field, 3, **scope)
            for cpus in only_some:
                with pytest.raises(decisions.DecisionSizeInvalid):
                    _write(fleet, field, cpus, **scope)
        _write(fleet, field, everywhere[-1], kind="org")
    fleet.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_size.SOLD, str(device))
    sold = vm_size.CLASSES[vm_size.SOLD].cpus
    _write(fleet, "vm_size.cpus", sold[-1], device_id=device)  # the class's largest size, offered by it alone
    assert _state(fleet, str(device))["vm_size"]["cpus"] == sold[-1]
    beyond = next(cpus for entry in vm_size.CLASSES.values() for cpus in entry.cpus if cpus not in sold)
    with pytest.raises(decisions.DecisionSizeInvalid):
        _write(fleet, "workvm.max_size", beyond, device_id=device)


def test_the_most_specific_value_wins_and_a_withdrawn_override_falls_back(world: World, fleet: Fleet) -> None:
    device, other = _platform(fleet), _platform(fleet)
    _write(fleet, "idle.session_s", 900, device_id=UUID(device))
    _write(fleet, "idle.vm_s", 1200, kind="platform")
    found = _state(fleet, device)
    assert (found["idle"]["session_s"], found["idle"]["vm_s"]) == (900, 1200)
    # another device keeps the platform default; two devices of one kind get the same values whatever they ran with
    assert (_state(fleet, other)["idle"]["session_s"], _state(fleet, other)["idle"]["vm_s"]) == (1800, 1200)
    _write(fleet, "idle.session_s", None, device_id=UUID(device))
    assert _state(fleet, device)["idle"]["session_s"] == 1800
    # the platform default changes every device at once
    _write(fleet, "idle.workvm_s", 900)
    assert _state(fleet, device)["idle"]["workvm_s"] == _state(fleet, other)["idle"]["workvm_s"] == 900
    # rule E-66: every overwritten value is kept
    kept = fleet.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'device_decision'")[0][0]
    assert kept == 2  # the withdrawn override and the changed platform default


def test_every_device_is_told_to_keep_no_reserve_whatever_is_stored(fleet: Fleet) -> None:
    """contracts/changes/ADR-5856.md: `pool` is 0 and 0 for every device, although the defaults a migration stored (1
    and 1) and an override of an earlier hub are still there (rule E-66)."""
    device = _platform(fleet)
    fleet.execute(
        "INSERT INTO hub.device_decision (id, device_id, device_kind, field, value, updated_at)"
        " VALUES (gen_random_uuid(), %s, NULL, 'pool.session', '1', now())",
        device,
    )
    stored = fleet.rows(
        "SELECT field, value FROM hub.device_decision WHERE field IN ('pool.session', 'pool.workvm') ORDER BY field"
    )
    assert stored == [("pool.session", 1), ("pool.session", 1), ("pool.workvm", 1)]
    assert _state(fleet, device)["pool"] == {"session": 0, "workvm": 0}


def test_only_a_value_of_the_device_itself_counts_as_set_by_a_person(fleet: Fleet) -> None:
    """`workvm.max_size_by_person` (ADR-2054 as corrected on 2026-12-24): true for an override of this one device, false
    for a platform or kind default and once the override is withdrawn; another device is not touched."""
    device, other = _platform(fleet), _platform(fleet)
    _write(fleet, "workvm.max_size", 4)
    assert _whole(fleet, device)["decisions"]["workvm"] == {"max_size": 4, "max_size_by_person": False}
    _write(fleet, "workvm.max_size", 2, kind="platform")
    assert _state(fleet, device)["workvm"] == {"max_size": 2, "max_size_by_person": False}
    _write(fleet, "workvm.max_size", 8, device_id=UUID(device))
    assert _whole(fleet, device)["decisions"]["workvm"] == {"max_size": 8, "max_size_by_person": True}
    assert _state(fleet, other)["workvm"] == {"max_size": 2, "max_size_by_person": False}
    _write(fleet, "workvm.max_size", None, device_id=UUID(device))
    assert _state(fleet, device)["workvm"] == {"max_size": 2, "max_size_by_person": False}


def test_the_carry_of_operator_root_writes_what_differs_from_the_kind_default(world: World, fleet: Fleet) -> None:
    """`carry_operator_root` (Review 1 of #1966): an explicit former value is carried over once where it differs from
    the default of the device's kind - `on` on an organization's device (default off), `off` on a platform device
    (default on, ADR-465 section 6) - and never again while the device has an override row; a value equal to the kind
    default writes nothing."""
    platform = UUID(_platform(fleet))
    other_platform = UUID(_platform(fleet))
    device = UUID(fleet.org_device(world.public_org(), {}).id)
    now = fleet.hub.clock()
    with fleet.hub.pool.connection() as connection, connection.transaction():
        assert decisions.carry_operator_root(connection, other_platform, True, now=now) is False  # the kind default
        assert decisions.carry_operator_root(connection, device, False, now=now) is False  # the kind default
        assert decisions.carry_operator_root(connection, platform, False, now=now) is True
        assert decisions.carry_operator_root(connection, platform, False, now=now) is False
        assert decisions.carry_operator_root(connection, device, True, now=now) is True
        assert decisions.carry_operator_root(connection, device, True, now=now) is False
    rows = fleet.rows(
        "SELECT device_id, value FROM hub.device_decision WHERE field = 'guest_operator_root' AND device_id IS NOT NULL"
        " ORDER BY updated_at, device_id"
    )
    assert sorted((str(row[0]), row[1]) for row in rows) == sorted([(str(platform), False), (str(device), True)])
    assert _state(fleet, str(platform))["guest_operator_root"] is False
    audit = fleet.rows(
        "SELECT actor_kind, org_id, device_id, detail FROM hub.audit WHERE action = 'device.decision' ORDER BY seq"
    )
    assert [(row[0], row[1], row[2], row[3]["value"]) for row in audit] == [
        ("device", None, platform, False),  # a platform device: no organization's audit
        ("device", audit[1][1], device, True),
    ]
    assert audit[1][1] is not None
    assert decisions.carried_value({"alert": "guest_operator_root_on", "value": 1}) is True
    assert decisions.carried_value({"alert": "guest_operator_root_off", "value": 0}) is False
    assert decisions.carried_value({"alert": "config_moved", "value": 1}) is None
    assert decisions.carried_value({"value": 1}) is None


def test_a_carry_that_fails_stays_open_and_the_others_go_on(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`carry_pass`: a device whose carry fails is logged and stays open for the next run; the job goes on with the
    others, writes theirs and hints them."""
    failing = UUID(fleet.org_device(world.public_org(), {}).id)
    carried = UUID(fleet.org_device(world.public_org(), {}).id)
    with fleet.hub.pool.connection() as connection, connection.transaction():
        decisions.ask_carry(connection, failing, True, now=fleet.hub.clock())
        decisions.ask_carry(connection, carried, True, now=fleet.hub.clock())
    original = decisions.carry_operator_root

    def carry(connection: Any, device: UUID, value: bool, *, now: Any) -> bool:
        if device == failing:
            raise RuntimeError("the device's row is gone")
        return original(connection, device, value, now=now)

    monkeypatch.setattr(decisions, "carry_operator_root", carry)
    assert decisions.carry_pass(fleet.hub) == [carried]
    assert "the carry of a former operator root failed" in caplog.text
    open_rows = fleet.rows("SELECT device_id FROM hub.device_decision_carry WHERE decided_at IS NULL")
    assert [row[0] for row in open_rows] == [failing]
    monkeypatch.setattr(decisions, "carry_operator_root", original)
    assert decisions.carry_pass(fleet.hub) == [failing]  # the next run takes it


def test_the_default_models_come_from_the_catalog_and_need_no_statement() -> None:
    """decisions/CLI-355.md decision 9: `default_models` is the catalog's `first_program_defaults`, read from the
    hub's configuration (no statement, ADR-1191); a catalog without them leaves the field out, and the device then
    refuses such a start (`decision_missing default_models.opus`)."""
    document = json.loads((REPO_ROOT / "contracts/model-catalog.example.json").read_text(encoding="utf-8"))
    without = {key: value for key, value in document.items() if key != "first_program_defaults"}

    def request(catalog: dict[str, Any]) -> Any:
        config = SimpleNamespace(model_catalog=parse_model_catalog(catalog))
        return SimpleNamespace(state=SimpleNamespace(config=config, connection=None))

    assert model_decisions.provide(request(document)) == {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-5"}
    assert model_decisions.provide(request(without)) is decisions.OMIT


def test_the_guest_changes_of_the_models_come_from_the_catalog_and_need_no_statement() -> None:
    """The amendment of decisions/CLI-355.md decision 9 (2026-12-23): `model_guest_changes` names each model of the
    catalog whose entry has `requires_guest_change` with that change - the two 5.6 models need the golden of
    `CLI-355-default-models` -, read from the hub's configuration (no statement, ADR-1191) and computed once with the
    catalog; always sent, empty when no model names a change, so a runner of the amendment never misses it for a
    catalog without such a model."""
    document = json.loads((REPO_ROOT / "contracts/model-catalog.example.json").read_text(encoding="utf-8"))
    plain = json.loads(json.dumps(document))
    for entry in plain["models"].values():
        entry.pop("requires_guest_change", None)

    def request(catalog: dict[str, Any]) -> Any:
        config = SimpleNamespace(model_catalog=parse_model_catalog(catalog))
        return SimpleNamespace(state=SimpleNamespace(config=config, connection=None))

    assert model_decisions.guest_changes(request(document)) == {
        "claude-opus-5-6": "CLI-355-default-models",
        "claude-sonnet-5-6": "CLI-355-default-models",
    }
    assert model_decisions.guest_changes(request(plain)) == {}
    assert model_decisions.FIELDS[model_decisions.GUEST_CHANGES] is model_decisions.guest_changes


def test_the_idle_times_of_session_vms_give_way_while_sessions_wait_for_room() -> None:
    """A longer stored time is cut to `PRESSURE_IDLE_SECONDS`, a shorter one stays, and the other idle times are not
    touched (that the hub knows of the waiting sessions: `tests/platform/hub/failover/test_replaced_start.py`)."""
    stored = {"idle.session_s": 1800, "idle.vm_s": 120, "idle.workvm_s": 600}

    def named(*, waits: bool) -> object:
        request = decisions.DecisionRequest(cast(Any, None), stored, "platform", None, waits=waits)
        return decisions.FIELDS["idle"](request)

    assert named(waits=False) == {"session_s": 1800, "vm_s": 120, "workvm_s": 600}
    assert named(waits=True) == {"session_s": decisions.PRESSURE_IDLE_SECONDS, "vm_s": 120, "workvm_s": 600}
    for name in decisions.GIVES_WAY:
        decisions.check(f"idle.{name}", decisions.PRESSURE_IDLE_SECONDS)  # within the bounds a device takes


def test_compose_of_an_unknown_device_names_nothing(fleet: Fleet) -> None:
    """A device the hub does not know (removed between the request's check and the read) gets no decisions."""
    with fleet.hub.pool.connection() as connection:
        state = cast(Any, SimpleNamespace(connection=connection, device_id=uuid.uuid4()))
        assert decisions.compose(state) == {}


def test_a_stored_value_of_no_leaf_or_outside_its_form_counts_as_none() -> None:
    """`resolve` passes over a field `LEAVES` does not name (a row of a later package's field before its hub) and a
    value outside its form; the next less specific value applies."""
    rows: list[tuple[str, object, int]] = [
        ("nothing.known", 1, 2),
        ("idle.vm_s", 600, 0),
        ("idle.vm_s", "900", 2),
    ]
    assert decisions.resolve(rows) == {"idle.vm_s": 600}
    with pytest.raises(decisions.DecisionInvalid, match="is no decision"):
        decisions.check("nothing.known", 1)


@pytest.mark.parametrize("url", ["https://[::1/?q={q}", "https://search.example:99999/?q={q}", "https://:0/?q={q}"])
def test_a_search_url_that_cannot_be_parsed_is_refused(url: str) -> None:
    """A template `urlsplit` refuses (an open IPv6 bracket, a port out of range) or without a host is no value."""
    with pytest.raises(decisions.DecisionInvalid):
        decisions.check("browser.search_url", url)


def test_an_org_device_gets_no_operator_root(world: World, fleet: Fleet) -> None:
    draft = world.public_org()
    device = fleet.org_device(draft, {})
    _ACTORS[device.id] = device
    found = _state(fleet, device.id)
    assert found["guest_operator_root"] is False
    assert {name: value for name, value in found.items() if name != "guest_operator_root"} == {
        name: value for name, value in PLATFORM_DECISIONS.items() if name != "guest_operator_root"
    }


def test_a_leaf_without_a_value_is_left_out(fleet: Fleet) -> None:
    """The device then refuses the work that needs it (`decision_missing <field>`); the hub sends no stand-in."""
    device = _platform(fleet)
    fleet.execute("UPDATE hub.device_decision SET value = NULL WHERE field IN ('queue.workvm_s', 'queue.mac_s')")
    fleet.execute("UPDATE hub.device_decision SET value = NULL WHERE field = 'log_max_mib'")
    found = _state(fleet, device)
    assert "queue" not in found
    assert "log_max_mib" not in found
    fleet.execute("UPDATE hub.device_decision SET value = 'false' WHERE field = 'idle.mac_s'")  # outside its form
    assert "mac_s" not in _state(fleet, device)["idle"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("idle.session_s", 59),
        ("idle.session_s", "1800"),
        ("idle.session_s", True),
        ("pool.session", 0),
        ("pool.workvm", 1),
        ("workvm.max_size", 17),
        ("guest_operator_root", 1),
        ("browser.search_url", "https://search.example/?q=x"),
        ("browser.search_url", "ftp://search.example/?q={q}"),
        ("vm_size.memory_mib", 8192),
        ("nothing", 1),
    ],
)
def test_a_value_outside_its_form_is_never_written(fleet: Fleet, field: str, value: object) -> None:
    device = _platform(fleet)
    with pytest.raises(decisions.DecisionInvalid):
        _write(fleet, field, value, device_id=UUID(device))


def test_the_scopes_of_a_write_are_checked(fleet: Fleet) -> None:
    device = _platform(fleet)
    with pytest.raises(decisions.DecisionInvalid):
        _write(fleet, "idle.vm_s", 600, device_id=UUID(device), kind="org")
    with pytest.raises(decisions.DecisionInvalid):
        _write(fleet, "idle.vm_s", 600, kind="central")
    with pytest.raises(decisions.DecisionInvalid):
        _write(fleet, "idle.vm_s", None)
    # operator root has only the defaults of the two kinds: withdrawing one would leave those devices without it
    with pytest.raises(decisions.DecisionInvalid, match="no platform default"):
        _write(fleet, "guest_operator_root", None, kind="org")
    _write(fleet, "idle.vm_s", 900, kind="org")
    _write(fleet, "idle.vm_s", None, kind="org")  # the platform default applies again
    _write(fleet, "browser.search_url", "https://search.example/?q={q}", device_id=UUID(device))
    assert _state(fleet, device)["browser"]["search_url"] == "https://search.example/?q={q}"


def test_the_registries_of_the_later_packages(fleet: Fleet) -> None:
    """A later package adds a file of its own area (`<area>/decisions.py`, `<area>/session_decisions.py`,
    `<area>/operation_decisions.py`); a field is provided by one area only, and never replaces a field of the entry."""

    def provide(_request: object) -> object:
        return 1

    with pytest.raises(RegistryError, match="provided by a and b"):
        decisions.collect([("a", {"x": provide}), ("b", {"x": provide})], DECISION_FIELDS)
    with pytest.raises(RegistryError, match="must be a mapping"):
        decisions.collect([("a", [provide])], SESSION_DECISION_FIELDS)
    with pytest.raises(RegistryError, match="needs a name and a provider"):
        decisions.collect([("a", {"x": 1})], OPERATION_DECISION_FIELDS)
    device = _platform(fleet)
    try:
        decisions.configure(DECISION_FIELDS, [("device", decisions.FIELDS), ("later", {"vm_health": lambda _r: {}})])
        assert _state(fleet, device)["vm_health"] == {}
        decisions.configure(DECISION_FIELDS, [("later", {"later": lambda _r: decisions.OMIT})])
        assert _state(fleet, device) == {}
        sessions = [{"session_id": "a", "vm": "kept"}, {"session_id": "b"}, {"session_id": "c"}]
        decisions.configure(SESSION_DECISION_FIELDS, [("later", {"vm": lambda _s, _e: {"a": "x", "b": "y"}})])
        decisions.session_fields(Any, sessions)  # type: ignore[arg-type]
        assert sessions == [{"session_id": "a", "vm": "kept"}, {"session_id": "b", "vm": "y"}, {"session_id": "c"}]
        body: dict[str, Any] = {"state": "accepted", "hold": "kept"}
        decisions.configure(OPERATION_DECISION_FIELDS, [("later", {"hold": provide, "wait": provide})])
        decisions.operation_fields(Any, body)  # type: ignore[arg-type]
        assert body == {"state": "accepted", "hold": "kept", "wait": 1}
    finally:
        for point in (DECISION_FIELDS, SESSION_DECISION_FIELDS, OPERATION_DECISION_FIELDS):
            decisions.configure(point)
    # as discovered: the fields of WP-00, the first program's default models (decisions/CLI-355.md decision 9) and the
    # guest changes of the models (its amendment of 2026-12-23), the bound of a held VM (ADR-093), the guest change of a
    # window (ADR-544) as the one session field, and no operation field yet
    found = sorted(decisions.providers(DECISION_FIELDS))
    later = [model_decisions.FIELD, model_decisions.GUEST_CHANGES, vmswitch_decisions.FIELD]
    assert found == sorted([*decisions.FIELDS, *later])
    assert dict(decisions.providers(SESSION_DECISION_FIELDS)) == session_decisions.FIELDS
    assert dict(decisions.providers(OPERATION_DECISION_FIELDS)) == {}


WAITING = 2_000
"""The attempts and the first children each that `_SESSIONS` adds, all for another reason than room: the read passes
over every one of them, its worst case."""
ENDED = 20_000
"""The ended sessions beside them; production holds far more of them than waiting ones."""
_SESSIONS = f"""
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, parent_session_id, retry_of, state, state_reason,
  created_at, ended_at)
SELECT {V7}, m.task_id, m.org_id, m.wg_id, m.owner_id, 1, m.id,
  CASE WHEN i <= %(waiting)s THEN m.id END,
  CASE WHEN i <= 2 * %(waiting)s THEN 'requested' ELSE 'stopped' END,
  CASE WHEN i <= 2 * %(waiting)s THEN 'device_offline' END,
  m.created_at, CASE WHEN i > 2 * %(waiting)s THEN m.created_at END
FROM hub.session m, generate_series(1, 2 * %(waiting)s + %(ended)s) i WHERE m.id = %(main)s
"""


def test_the_read_goes_by_an_index_with_many_devices_and_overrides(
    world: World, fleet: Fleet, migrated_db: HubDatabase
) -> None:
    """ADR-1191: one statement per device state, index lookups only; with 2,000 other devices' overrides (8,000 rows,
    in a transaction that is rolled back, so no device row is needed for them) and many waiting and ended sessions of
    the workgroup the device serves (`WAITING`, `ENDED`). Its time is printed and judged by no test (ADR-3753)."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device.id
    desk.online(desk.scene.device)
    _task, main = desk.started()
    _write(fleet, "idle.session_s", 3600, device_id=UUID(device))
    with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction(force_rollback=True):
        connection.execute(_SESSIONS, {"waiting": WAITING, "ended": ENDED, "main": main})
        connection.execute("ANALYZE hub.session")
        connection.execute("ALTER TABLE hub.device_decision DROP CONSTRAINT device_decision_device_id_fkey")
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.device_decision (id, device_id, field, value, updated_at)"
                " VALUES (%s, %s, %s, %s, now())",
                [
                    (uuid.uuid4(), other, field, json.dumps(600))
                    for other in (uuid.uuid4() for _ in range(2000))
                    for field in ("idle.session_s", "idle.vm_s", "idle.workvm_s", "idle.browser_s")
                ],
            )
        connection.execute("ANALYZE hub.device_decision")
        plan = "\n".join(
            str(row[0]) for row in connection.execute("EXPLAIN " + decisions.STORED_SQL, (UUID(device),)).fetchall()
        )
        assert "Seq Scan on device_decision" not in plan, plan
        assert "Seq Scan on session" not in plan, plan
        worst = 0.0
        for _ in range(20):
            started = time.perf_counter()
            row = connection.execute(decisions.STORED_SQL, (UUID(device),)).fetchone()
            worst = max(worst, time.perf_counter() - started)
        assert row is not None
        assert decisions.resolve([(str(i[0]), i[1], int(i[2])) for i in row[2]])["idle.session_s"] == 3600
        assert row[3] is False  # every waiting session was read, and none waits for room
    # the row `WORK decisions.STORED_SQL` of the response times judges it
    measured("decisions.STORED_SQL", worst, "the slowest of 20 reads among 8,000 overrides and 4,000 waiting sessions")


def test_the_hub_keeps_no_number_of_vms_of_an_enrollment() -> None:
    """contracts/changes/VM-SLOTS.md: the hub keeps the reported memory and pool of both signed forms alike and counts
    nothing from them; one slot counter alone is no form."""
    from pydantic import ValidationError  # noqa: PLC0415

    from agent_hub.device.enroll import Capacity, enrolled_capacity  # noqa: PLC0415

    kept = {"vm_memory_budget_mib": 65536, "vm_memory_used_mib": 8192, "pool_ready": 0}
    for former in ({}, {"vm_slots_total": 0, "vm_slots_free": 0}, {"vm_slots_total": 8, "vm_slots_free": 7}):
        assert enrolled_capacity(Capacity.model_validate(kept | former)) == kept
    for mixed in ({"vm_slots_total": 0}, {"vm_slots_free": 0}, {"sessions_per_vm": 1}):
        with pytest.raises(ValidationError):
            Capacity.model_validate(kept | mixed)
