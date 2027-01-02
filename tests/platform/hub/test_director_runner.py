"""The web suite's device double reports its devices' runner like a current runner (WEB-04 decision 16): the hub's
minimum runner version (KONZEPT E-89) and, for a device without one, the device class sold (ADR-1085 D15), without
which the hub places no session on them (`agent_hub.scheduler.load`)."""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_core.signing import b64url_encode
from agent_hub import vm_size
from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.keys import Identity
from agent_hub.device import runner_version
from agent_hub.features import Switches
from tests.platform.hub.conftest import TEST_PUBLIC_URL, FixedClock, HubDatabase, HubHarness, hub_environ

REPO_ROOT = Path(__file__).resolve().parents[3]


def script(name: str) -> ModuleType:
    """A module of `scripts/` (no package), registered under its name (its dataclasses look themselves up there)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def director_module() -> ModuleType:
    return script("hub_test_director")


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Any:
    with ConnectionPool(migrated_db.writer_url, min_size=1, max_size=2, open=True) as found:
        yield found


@pytest.fixture
def clock() -> FixedClock:
    """The hub's clock at the real time: the double signs its requests with it (`agent-time`, 120 s window)."""
    return FixedClock(datetime.now(UTC))


@pytest.fixture
def hub_config(scene_db: HubDatabase, switches: Switches | None, director_module: ModuleType) -> HubConfig:
    """The test hub with the double's platform root key (`ROOT_SEED`, the key `scripts/hub_test_server.py` compiles in),
    so the double enrolls and certifies its devices as in the web suite."""
    root = director_module.ed25519_private(director_module.ROOT_SEED).public_key().public_bytes_raw()
    config = load_config(hub_environ(scene_db, AGENT_HUB_PLATFORM_ROOT_KEY=b64url_encode(root)))
    return config if switches is None else dataclasses.replace(config, features=switches)


def insert_platform_device(pool: Any, *, vm_class: str | None = None) -> str:
    """A platform device as enrolment leaves it: no runner version and no class (or `vm_class` an operator set)."""
    device_id = str(uuid.uuid4())
    identity = Identity.generate()
    at = datetime.now(UTC)
    with pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device_id, at)
        )
        connection.execute(
            "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch,"
            " capacity, updated_at, vm_class) VALUES (%s, 'platform', %s, %s, 'active', %s, '0.1.0', 'darwin',"
            " 'arm64', %s, %s, %s)",
            (device_id, identity.kem_public(), identity.sig_public(), at, Jsonb({}), at, vm_class),
        )
    return device_id


def stored(pool: Any, device_id: str) -> tuple[Any, ...]:
    """The device's runner version and class, and whether the scheduler's two device conditions hold: its runner meets
    the minimum (`runner_version.meets_sql`) and its class offers the smallest size (`vm_size.offered_sql`, NULL and so
    no candidate without a class)."""
    with pool.connection() as connection:
        row = connection.execute(
            f"SELECT d.runner_version, d.vm_class, {runner_version.meets_sql('d')},"
            f" COALESCE({vm_size.offered_sql('d', str(vm_size.MIN_CPUS))}, false) FROM hub.device d WHERE d.id = %s",
            (device_id,),
        ).fetchone()
    assert row is not None
    return tuple(row)


def test_a_connection_reports_the_minimum_runner_version_and_the_class_sold(
    director_module: ModuleType, pool: Any
) -> None:
    device_id = insert_platform_device(pool)
    assert stored(pool, device_id) == (None, None, False, False)  # what the hub never places work on
    director = director_module.Director("http://127.0.0.1:9", pool)
    director.set_online(device_id, True)
    assert stored(pool, device_id) == (runner_version.MINIMUM, vm_size.SOLD, True, True)
    online = presence(pool, device_id)
    assert online is not None
    assert (online[0], online[1]) == (None, False)  # the sweep of outdated devices never looks at the double
    director.set_online(device_id, False)
    offline = presence(pool, device_id)
    assert offline is not None
    assert offline[0] is not None  # the hub keeps the row with the time of the disconnect
    assert stored(pool, device_id) == (runner_version.MINIMUM, vm_size.SOLD, True, True)


def presence(pool: Any, device_id: str) -> tuple[Any, ...] | None:
    """The device's presence row: when it disconnected (None while online) and `runner_reported`."""
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT disconnected_at, runner_reported FROM hub.device_presence WHERE device_id = %s", (device_id,)
        ).fetchone()
    return None if row is None else tuple(row)


def test_a_device_the_double_creates_runs_a_current_runner_offline_and_online(
    director_module: ModuleType, hub: HubHarness
) -> None:
    director = director_module.Director(TEST_PUBLIC_URL, hub.pool)
    director.http = hub.base  # the requests go to the test hub app
    away = director.create_device(False)
    assert stored(hub.pool, away) == (runner_version.MINIMUM, vm_size.SOLD, True, True)
    assert presence(hub.pool, away) is None  # created offline: never connected
    here = director.create_device(True)
    assert stored(hub.pool, here) == (runner_version.MINIMUM, vm_size.SOLD, True, True)
    online = presence(hub.pool, here)
    assert online is not None
    assert (online[0], online[1]) == (None, False)


def test_a_refused_enrollment_creates_no_device(
    director_module: ModuleType, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    director = director_module.Director(TEST_PUBLIC_URL, hub.pool)
    # a client without the harness's own contract check, so that the hub itself refuses the invalid capacity
    director.http = TestClient(hub.app, base_url=TEST_PUBLIC_URL)
    monkeypatch.setattr(director_module, "HELD_VMS", -1)  # a negative memory breaks the enrollment's contract
    with pytest.raises(RuntimeError, match="enrollment refused"):
        director.create_device(False, 0)
    assert director.devices == []
    with hub.pool.connection() as connection:
        assert connection.execute("SELECT count(*) FROM hub.device").fetchone() == (0,)


def test_a_class_the_device_has_stays(director_module: ModuleType, pool: Any) -> None:
    device_id = insert_platform_device(pool, vm_class="M5")
    director = director_module.Director("http://127.0.0.1:9", pool)
    director.report_runner(device_id)
    director.report_runner(device_id)  # every connection reports again; nothing changes
    assert stored(pool, device_id)[:2] == (runner_version.MINIMUM, "M5")


def test_the_org_devices_of_the_volume_data_set_run_a_current_runner(pool: Any) -> None:
    volume = script("hub_test_volume")
    actor = volume.Actor(str(volume.uuid7()), "device", Identity.generate())
    with pool.connection() as connection, connection.transaction():
        volume.insert_org_device(connection, actor, str(uuid.uuid4()), volume.now())
    assert stored(pool, actor.id) == (runner_version.MINIMUM, vm_size.SOLD, True, True)
