"""U-HUB-credentials (timing, rule E-87, ADR-1191 sections 2 and 6): the two calls that decide where a subscription
login runs (ADR-538 section 2a) answer within the maximum for every single call at a volume like production's - the
choice of a device that hosts logins (`GET /v1/me/devices` with a login purpose, `purposes.HOSTS_LOGINS_SQL`) and the
new login a client sends to it (`POST /v1/device-requests`, `store._login_host`).

Both read the certificates of the central executors (`hub.central_certificate`), which the hub never deletes: beside
the requests, records and notices of `login_timing.estate` lie the long history of `test_executors_timing.SEED` and
`DEVICES` devices of the organization, online and with work VMs, every tenth of them named by a certificate. Each call
is measured at the hub (`AtHub`). The volume is an estimate of production's: no production row was read.

Each test sends its one call alone, so `scripts/measure_response_time.py` takes the rows of both calls from here."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.requests import purposes
from tests.platform.hub import statement_budget
from tests.platform.hub.central.test_executors_timing import CERTIFICATES, SEED
from tests.platform.hub.central.test_executors_timing import DEVICES as CERTIFIED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND, SEEDED, estate, report, status
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_device import _request
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, _PRESENCE, DEVICES
from tests.platform.hub.subscriptions import test_records as further
from tests.platform.hub.subscriptions.test_org_owned import LOGIN_FEATURES
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

_HOSTS = """
UPDATE hub.device SET features = %(features)s, capacity = capacity || '{"workvm_disk_base_mib": 15360}'
"""
_NAMED = """
INSERT INTO hub.central_certificate (device_id, seq, sig, created_at)
SELECT d.id, 0, decode(repeat('00', 64), 'hex'), %(now)s
FROM (SELECT id, row_number() OVER (ORDER BY id) AS place FROM hub.device WHERE NOT id = ANY(%(own)s::uuid[])) d
WHERE d.place %% 10 = 0
"""


@pytest.fixture
def many_devices(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The volume of the module docstring, as marked fixture setup: its bulk rows are the test's own SQL."""
    scene, now = desk.scene, desk.hub.clock()
    status(desk.put(scene.writer, desk.record(scene.writer, further.KIND), 0), 200)
    template = _request(desk, scene.writer, scene.device)
    own = [scene.device.id, scene.other_device.id]
    values = {"device": scene.device.id, "now": now, "own": own, "features": LOGIN_FEATURES}
    with statement_budget.fixture_setup("many_devices"):
        estate(desk, owner, template)
        with owner.transaction():
            owner.execute(_DEVICES, {**values, "count": DEVICES})
            owner.execute(_PRESENCE, values)
            owner.execute(_HOSTS, values)
            owner.execute(SEED, {"certificates": CERTIFICATES, "devices": CERTIFIED})
            owner.execute(_NAMED, values)
        owner.execute("ANALYZE hub.device, hub.org_member, hub.wg_device, hub.device_presence, hub.central_certificate")
    quiet(migrated_db, *SEEDED, "hub.wg_device", "hub.device_presence", "hub.central_certificate")


@pytest.mark.usefixtures("many_devices")
def test_the_choice_of_a_device_that_hosts_logins_answers_within_the_maximum(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = desk.scene.writer
    query = {"purpose": purposes.SUBSCRIPTION_LOGIN, "wg": desk.scene.wg}
    hub = AtHub(desk, monkeypatch)
    figure = hub.slowest(lambda: status(writer.browser.get("/v1/me/devices", params=query), 200))
    report({"GET /v1/me/devices?purpose=subscription_login": figure})
    found = writer.browser.get("/v1/me/devices", params=query).json()
    able = [purposes.SUBSCRIPTION_LOGIN in row["can"] for row in found["devices"]]
    assert (len(able), able.count(False)) == (DEVICES + 2, DEVICES // 10)  # the certified ones host no login
    assert found["preferred"] is not None
    assert figure < BOUND


@pytest.mark.usefixtures("many_devices")
def test_a_new_login_is_stored_within_the_maximum(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    hub = AtHub(desk, monkeypatch)
    worst = 0.0
    for _ in range(20):
        sent = {"envelope": desk.request(writer, device, "claude.login")}  # sealed outside the measure
        worst = max(
            worst, hub.once(lambda body=sent: status(writer.browser.post("/v1/device-requests", json=body), 200))
        )
    report({"POST /v1/device-requests (claude.login stored)": worst})
    assert worst < BOUND
