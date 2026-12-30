"""ADR-1191 (rule E-87): the open call `POST /v1/device/outbox` with a `runner.alert guest_operator_root_on` and the
job `device.decision_carry` that carries it over answer within the maximum on every request and every run (Review 1 of
#1966; `agent_hub.device.decisions.ask_carry`, `carry_pass`).

The push writes one row of `hub.device_decision_carry` and nothing else for the alert; the job writes the override with
its audit row. Volume: 8,000 decisions of 2,000 other devices and 2,000 closed carries of other devices
(the foreign keys are dropped in this test's own database, so no device row is needed for them). Each round withdraws
the measured device's override and its carry first, so every push asks again and every run carries over again.

The test judges only these times, so it is marked `timing` and runs only in a measuring run (ADR-3753); what the push
and the job do is proved in every run by `test_operator_root_carry.py`."""

from __future__ import annotations

import json
import time
import uuid

import pytest

from agent_hub.device import decisions
from agent_hub.http import maximum
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox

BUDGET_S = maximum.DEFAULT_SECONDS
ROUNDS = 20
ALERT = {"alert": "guest_operator_root_on", "value": 1}


def _seed(migrated_db: HubDatabase) -> None:
    with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
        connection.execute("ALTER TABLE hub.device_decision DROP CONSTRAINT device_decision_device_id_fkey")
        connection.execute("ALTER TABLE hub.device_decision_carry DROP CONSTRAINT device_decision_carry_device_id_fkey")
        others = [uuid.uuid4() for _ in range(2000)]
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.device_decision (id, device_id, field, value, updated_at)"
                " VALUES (%s, %s, %s, %s, now())",
                [
                    (uuid.uuid4(), other, field, json.dumps(600))
                    for other in others
                    for field in ("idle.session_s", "idle.vm_s", "idle.workvm_s", "idle.browser_s")
                ],
            )
            cursor.executemany(
                "INSERT INTO hub.device_decision_carry (device_id, value, requested_at, decided_at)"
                " VALUES (%s, true, now() - interval '1 day', now())",
                [(other,) for other in others],
            )
        connection.execute("ANALYZE hub.device_decision")
        connection.execute("ANALYZE hub.device_decision_carry")


@pytest.mark.timing
def test_the_push_and_the_carry_stay_within_the_maximum(outbox: Outbox, migrated_db: HubDatabase) -> None:
    outbox.desk.execute("UPDATE hub.device SET kind = 'org' WHERE id = %s", outbox.device.id)
    _seed(migrated_db)
    device = outbox.device.id
    pushes: list[float] = []
    runs: list[float] = []
    for seq in range(1, ROUNDS + 1):
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute(
                "DELETE FROM hub.device_decision WHERE device_id = %s AND field = 'guest_operator_root'", (device,)
            )
            connection.execute("DELETE FROM hub.device_decision_carry WHERE device_id = %s", (device,))
        started = time.perf_counter()
        response = outbox.push(outbox.audit(seq, "runner.alert", ALERT))
        pushes.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
        started = time.perf_counter()
        carried = decisions.carry_pass(outbox.hub)
        runs.append(time.perf_counter() - started)
        assert [str(found) for found in carried] == [device]
    figures = {
        "push": (max(pushes) * 1000, sorted(pushes)[ROUNDS // 2] * 1000),
        "carry_pass": (max(runs) * 1000, sorted(runs)[ROUNDS // 2] * 1000),
    }
    print("timing slowest/median ms", {name: f"{a:.1f}/{b:.1f}" for name, (a, b) in figures.items()})
    assert max(pushes) < BUDGET_S, pushes
    assert max(runs) < BUDGET_S, runs
