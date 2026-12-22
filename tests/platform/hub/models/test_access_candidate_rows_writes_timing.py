"""U-HUB-models (timing, rule E-87, ADR-1191 section 6, ADR-1963 section 2): `PUT /v1/subscriptions/{id}` (open call
V25) and `DELETE /v1/subscriptions/{id}` of a record that the prepared candidate lists hold, at 1,000 candidates of one
organization (one and ten owners, the estate of `test_access_candidate_rows_timing.py`), in both modes - the platform
log grants the organization the operator's subscriptions and the records' owner holds the operator's role, and every
written record is put into the pool as well, so it reaches the list of each mode.

The routes announce the lists the write moved after their commit (`candidate_rows.moved`, option (b) of the
coordinating session on 2026-12-22) and the notification worker builds them after the answer; the request does no
rebuild. Measured by the hub (`hub.request ... ms=`), every request: with the announcement (the code) and, for the
figures before and after, with the rebuild in the write's transaction as an earlier head of #1963 made it
(`candidate_rows.rebuild_record` called in the route's transaction, `_rebuilding`, `_deleting`). The figures are printed
(`E-87 write ...`); the requests decide no verdict (V25 is an open call)."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable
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
def test_a_write_of_a_record_the_lists_hold_is_measured_with_and_without_the_rebuild_in_its_transaction(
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
            4 * TRIES,
        )
    ]
    with keys.hub.pool.connection() as connection, connection.transaction():
        for record in owned:
            store.set_use(connection, record, UUID(reader.id), pool=True, orgs=[keys.org], now=keys.hub.clock())
    assert _build(keys) == 2
    announced: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: announced.append(ids))
    real_moved_count = len(announced)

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

    def in_write(call: Callable[[UUID], float], record: UUID) -> float:
        """The route with the rebuild in the write's transaction, as an earlier head made it (`_rebuilding`)."""
        with monkeypatch.context() as patch:
            patch.setattr(store, "set_use", _rebuilding(store.set_use, keys))
            return call(record)

    figures: dict[str, list[float]] = {"PUT": [], "PUT in the write": [], "DELETE": [], "DELETE in the write": []}
    for index in range(TRIES):
        figures["PUT"].append(put(owned[4 * index]))
        figures["PUT in the write"].append(in_write(put, owned[4 * index + 1]))
        figures["DELETE"].append(delete(owned[4 * index + 2]))
        figures["DELETE in the write"].append(_deleting(keys, monkeypatch, delete, owned[4 * index + 3]))
    assert len(announced) > real_moved_count
    print(
        "".join(
            f"\nE-87 write {name}: slowest {max(found):.1f} ms, median {sorted(found)[len(found) // 2]:.1f} ms;"
            f" ms {[round(item, 1) for item in found]}"
            for name, found in figures.items()
        )
    )


def _rebuilding(set_use: Callable[..., Any], keys: Keys) -> Callable[..., Any]:
    """`store.set_use` followed by the rebuild of the record's lists in the same transaction (the earlier head)."""

    def rebuilt(connection: Any, record_id: UUID, owner: UUID, **options: Any) -> Any:
        found = set_use(connection, record_id, owner, **options)
        candidate_rows.rebuild_record(connection, record_id, keys.hub.clock())
        return found

    return rebuilt


def _deleting(keys: Keys, monkeypatch: pytest.MonkeyPatch, delete: Callable[[UUID], float], record: UUID) -> float:
    """`DELETE` with the rebuild of the record's lists in the write's transaction (the earlier head)."""
    from agent_hub.credentials import records  # noqa: PLC0415 - the route's delete

    real = records.delete_identity

    def deleting(connection: Any, identity: Any, **options: Any) -> Any:
        found = real(connection, identity, **options)
        candidate_rows.rebuild_record(connection, identity.id, keys.hub.clock())
        return found

    with monkeypatch.context() as patch:
        patch.setattr(records, "delete_identity", deleting)
        return delete(record)
