"""U-HUB-models (timing, rule E-87, ADR-1191 section 6, ADR-1963 section 2): `PUT /v1/subscriptions/{id}` (open call
V25) and `DELETE /v1/subscriptions/{id}` of a record that the prepared candidate lists hold, at 1,000 candidates of one
organization (one and ten owners, the estate of `test_access_candidate_rows_timing.py`), in both modes - the platform
log grants the organization the operator's subscriptions and the records' owner holds the operator's role, and every
written record is put into the pool as well, so it reaches the list of each mode.

The routes announce the lists the write moved after their commit (`candidate_rows.moved`, option (b) of the
coordinating session on 2026-12-22) and the notification worker builds them after the answer; the request does no
rebuild. Measured by the hub (`hub.request ... ms=`), every request of the route as it serves. The figures are printed
(`E-87 write ...`); the requests decide no verdict (V25 is an open call).

The figures of the rebuild in the write's transaction, which an earlier head of #1963 made, are recorded in V25 and
ADR-1963 section 2; this test no longer drives that design through the route, because the hub never serves it and its
answer would stand for the route in the response-time list (`scripts/measure_response_time.py` takes the newest)."""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.http import timing
from agent_hub.models import candidate_rows
from agent_hub.subscriptions import store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0
from tests.platform.hub.models.test_access_candidate_rows_timing import _build, bound, estate
from tests.platform.hub.orgs.support import REGISTERED, PlatformLog, insert_platform_entries

pytestmark = [pytest.mark.timing, pytest.mark.timeout(1200)]

__all__ = ["bound", "estate"]

LINE = re.compile(r"hub\.request method=(PUT|DELETE) route=/v1/subscriptions/\{id\} kind=\w+ status=(\d+) ms=([0-9.]+)")
TRIES = 10


def _sealed(owner: str, record: UUID, version: int) -> dict[str, Any]:
    fields = credential_format.new_header(
        id=str(record),
        owner=owner,
        kind="claude_subscription",
        version=version,
        epoch=1,
        author=owner,
        ts=format_time(T0),
    )
    sealed = credential_format.seal_credential(
        secrets.token_bytes(32), fields, secrets.token_bytes(2048), REGISTERED[owner].sig
    )
    return dict(sealed)


def _hub_ms(caplog: pytest.LogCaptureFixture) -> float:
    lines = [line for record in caplog.records if (line := LINE.search(record.getMessage())) is not None]
    assert len(lines) == 1, [record.getMessage() for record in caplog.records]
    assert lines[0].group(2) == "200", lines[0].group(0)
    return float(lines[0].group(3))


@pytest.mark.usefixtures("estate")
def test_a_write_of_a_record_the_lists_hold_is_measured(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    reader = keys.bill.scene.reader
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("role_grant", subject=reader.id, role="operator")
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())
    owned = [
        UUID(str(row[0]))
        for row in keys.rows(
            "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription' ORDER BY id LIMIT %s",
            reader.id,
            2 * TRIES,
        )
    ]
    with keys.hub.pool.connection() as connection, connection.transaction():
        for record in owned:
            store.set_use(connection, record, UUID(reader.id), pool=True, orgs=[keys.org], now=keys.hub.clock())
    assert _build(keys) == 2
    announced: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: announced.append(ids))

    def put(record: UUID) -> float:
        caplog.clear()
        body = {
            "record": _sealed(reader.id, record, 2),
            "expected_version": 1,
            "use": {"pool": True, "orgs": [keys.org]},
        }
        response = reader.browser.put(f"/v1/subscriptions/{record}", json=body)
        assert response.status_code == 200, response.text
        return _hub_ms(caplog)

    def delete(record: UUID) -> float:
        caplog.clear()
        response = reader.browser.delete(f"/v1/subscriptions/{record}")
        assert response.status_code == 200, response.text
        return _hub_ms(caplog)

    figures: dict[str, list[float]] = {"PUT": [], "DELETE": []}
    for index in range(TRIES):
        figures["PUT"].append(put(owned[2 * index]))
        figures["DELETE"].append(delete(owned[2 * index + 1]))
    # every write announced the lists it moved, and none rebuilt them in its request
    assert announced
    print(
        "".join(
            f"\nE-87 write {name}: slowest {max(found):.1f} ms, median {sorted(found)[len(found) // 2]:.1f} ms;"
            f" ms {[round(item, 1) for item in found]}"
            for name, found in figures.items()
        )
    )
