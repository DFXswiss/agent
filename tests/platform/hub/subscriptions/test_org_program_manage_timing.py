"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6): the routes that manage an organization's
subscriptions of the second program by their ID (ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second
program per organization") answer within 100 ms for every single call with 201 records - the primary one and `FURTHER`
further ones, the most an organization holds (`agent_hub.credentials.records.MAX_SUBSCRIPTIONS`).

Every record is sealed and signed as a client stores it, and has a reading, a need of a login and `ENDED` ended limits;
the primary one has them under both of its access keys. Behind them lie the records and limits of other owners of
`test_org_program_subscription_timing`. Every call is measured at the hub (`AtHub`), the cold first one of the list
right after a restart without a kept signature check included, and so is every statement (`agent_hub.http.timing`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from agent_hub.models import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, status
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_org_kas as kas
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_owned_timing import (
    AtHub,
    _header_text,
    _raw,
    _restart_without_warmed_signatures,
)
from tests.platform.hub.subscriptions.test_org_program_manage import (
    _ask,
    _list,
    _login,
    _primary,
    _put,
    _sealed,
    _studio,
    _write,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND
from tests.platform.hub.subscriptions.test_org_program_subscription_timing import (
    _OTHER_LIMITS,
    _OTHER_RECORDS,
    LIMITS,
    RECORDS,
    _store,
)

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

FURTHER = 200
"""The further records of the organization beside its primary one."""
ENDED = 60
"""Ended limits of every record: more than one page of its history (50)."""
_V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random ID of version 7, as the contract of a limit's history wants it."""
_HISTORY = f"""
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT {_V7}, k.key, 'exhausted', %(now)s - i * interval '1 hour', NULL, %(now)s - i * interval '50 minutes',
  %(org)s, {_V7}, %(device)s, %(now)s
FROM (SELECT id::text AS key FROM hub.credential WHERE owner_id = %(org)s AND kind = %(kind)s
      UNION ALL SELECT %(own)s) k, generate_series(1, %(count)s) i
"""
_READINGS = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
SELECT id, owner_id, %(windows)s, false, %(now)s - interval '5 minutes', %(device)s
FROM hub.credential WHERE owner_id = %(org)s AND kind = %(kind)s
"""
_NEEDS = """
INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)
SELECT id, owner_id, 'token_expired', 'human_check', %(now)s, %(now)s, %(device)s
FROM hub.credential WHERE owner_id = %(org)s AND kind = %(kind)s
"""


def _further(studio: Studio) -> list[str]:
    """`FURTHER` further records sealed by the admin under epoch 1, inserted as the hub stores them."""
    admin, now, ids = studio.scene.admin, studio.hub.clock(), []
    with studio.hub.pool.connection() as connection, connection.transaction():
        for _ in range(FURTHER):
            record_id = str(uuid7())
            record = _sealed(studio, admin, record_id)
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'org', %s, false)",
                (record_id, studio.org, KIND, _header_text(record), _raw(record["ct"]), _raw(record["sig"]), now, now),
            )
            ids.append(record_id)
    return ids


def _volume(studio: Studio, owner: Any, migrated_db: Any, primary: str) -> None:
    now = studio.hub.clock()
    windows = [
        {
            "window": "five_hour",
            "used_percent": 20,
            "resets_at": format_time(now + timedelta(hours=2)),
            "severity": None,
        }
    ]
    values = {
        "now": now, "org": studio.org, "kind": KIND, "device": studio.scene.device.id, "record": primary,
        "own": limits.own_key(studio.org, "openai"), "windows": Jsonb(windows),
    }  # fmt: skip
    with owner.transaction():
        for statement in (_READINGS, _NEEDS):
            owner.execute(statement, values)
        owner.execute(_HISTORY, {**values, "count": ENDED})
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
    tables = ("credential", "access_limit", "subscription_quota", "subscription_need")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))


def _reads(studio: Studio, hub: AtHub, primary: str, further: str) -> dict[str, float]:
    """The list, cold and warm, and what an admin and a device read of one record."""
    admin, client = studio.scene.admin, studio.desk.client(studio.scene.other_device)
    base = f"/v1/orgs/{studio.org}/subscriptions"
    found = {}
    for query in ("", "?records=sealed"):
        _restart_without_warmed_signatures()
        found[f"GET /v1/orgs/{{org}}/subscriptions{query}"] = hub.slowest(
            lambda q=query: status(admin.browser.get(base + q), 200)
        )
    rows = _list(studio, query="?records=sealed")["program_records"]
    assert [row["kind"] for row in rows] == [*[KIND] * (FURTHER + 1), kas.KAS]
    assert all(row["need"] is not None and row["reading"] is not None for row in rows[:-1])
    for name, record_id in (("primary", primary), ("further", further)):
        path = f"/v1/subscriptions/{record_id}"
        found[f"GET /v1/subscriptions/{{id}} ({name})"] = hub.slowest(lambda p=path: status(admin.browser.get(p), 200))
        found[f"GET /v1/subscriptions/{{id}}/limits ({name})"] = hub.slowest(
            lambda p=path: status(admin.browser.get(f"{p}/limits"), 200)
        )
        page = admin.browser.get(f"{path}/limits").json()
        assert (len(page["limits"]), page["next_cursor"] is None) == (50, False)
        found[f"GET /v1/subscriptions/{{id}}/limits?cursor= ({name})"] = hub.slowest(
            lambda p=path, c=page["next_cursor"]: status(admin.browser.get(f"{p}/limits", params={"cursor": c}), 200)
        )
        found[f"GET /v1/device/subscriptions/{{id}} ({name})"] = hub.slowest(
            lambda i=record_id: status(client.get(f"/v1/device/subscriptions/{i}"), 200)
        )
    listed = f"/v1/device/subscriptions?owner_id={studio.org}"
    found["GET /v1/device/subscriptions?kind="] = hub.slowest(lambda: status(client.get(f"{listed}&kind={KIND}"), 200))
    found["GET /v1/device/subscriptions"] = hub.slowest(lambda: status(client.get(listed), 200))
    return found


def _writes(studio: Studio, hub: AtHub, primary: str, ids: list[str]) -> dict[str, float]:
    """Every write of a record by an admin and by a device, `TRIES` of each on their own; the versions afterwards are
    1 + 2 * `TRIES` for the primary record and 1 + 3 * `TRIES` for `ids[0]`."""
    admin, device = studio.scene.admin, studio.scene.device
    found: dict[str, float] = {}

    def once(name: str, call: Any) -> None:
        found[name] = max(found.get(name, 0.0), hub.once(call))

    further = ids[0]
    for version in range(2, 2 + TRIES):
        for name, record_id in (("primary", primary), ("further", further)):
            sealed = _sealed(studio, admin, record_id, version, **PROGRAM_LOGIN, name=f"Seat {version}")
            once(
                f"PUT /v1/subscriptions/{{id}} ({name})",
                lambda r=sealed, v=version: status(_put(admin, r, v - 1), 200),
            )
    _online(studio, device)
    for version in range(2 + TRIES, 2 + 2 * TRIES):
        renewed = _sealed(studio, device, further, version)
        once(
            "PUT /v1/device/subscriptions/{id} (a renewal)",
            lambda r=renewed, v=version: status(_write(studio, r, v - 1), 200),
        )
    for step in range(TRIES):
        version = 2 + 2 * TRIES + step
        once("POST /v1/device-requests (slot)", lambda: status(_ask(studio, admin, further)[1], 200))
        request_id = _login(studio, further)
        answer = _sealed(studio, device, further, version)
        once(
            "PUT /v1/device/subscriptions/{id} (a login's answer)",
            lambda r=answer, v=version, q=request_id: status(_write(studio, r, v - 1, request_id=q), 200),
        )
        request_id = _login(studio, primary)
        answer = _sealed(studio, device, primary, 2 + TRIES + step)
        once(
            "PUT /v1/device/credentials/{owner}/{kind} (a login's answer, slot)",
            lambda r=answer, v=2 + TRIES + step, q=request_id: status(_store(studio, device, r, v - 1, q), 200),
        )
    return found


def _changes(studio: Studio, hub: AtHub, primary: str, ids: list[str]) -> dict[str, float]:
    """A removal and a creation in turn at the bound, by an admin and by a login, a creation beyond it, the rotation of
    the organization's key over every record and, at the end, the removal of the primary record."""
    admin, device = studio.scene.admin, studio.scene.device
    found: dict[str, float] = {}

    def once(name: str, call: Any) -> None:
        found[name] = max(found.get(name, 0.0), hub.once(call))

    for removed in ids[1 : 1 + TRIES]:
        once(
            "DELETE /v1/subscriptions/{id} (further)",
            lambda i=removed: status(admin.browser.delete(f"/v1/subscriptions/{i}"), 200),
        )
        by_login = ids.index(removed) % 2 == 0
        record_id = str(uuid7())
        request_id = _login(studio, record_id) if by_login else ""
        if by_login:
            sealed = _sealed(studio, device, record_id)
            once(
                "PUT /v1/device/subscriptions/{id} (a login creates)",
                lambda r=sealed, q=request_id: status(_write(studio, r, 0, request_id=q), 200),
            )
        else:
            sealed = _sealed(studio, admin, record_id)
            once(
                "PUT /v1/subscriptions/{id} (creates)",
                lambda r=sealed: status(_put(admin, r, 0, org_id=studio.org), 200),
            )
        beyond = _sealed(studio, admin, str(uuid7()))
        once(
            "PUT /v1/subscriptions/{id} (beyond the bound)",
            lambda r=beyond: status(_put(admin, r, 0, org_id=studio.org), 400),
        )
    held = studio.rows("SELECT id::text, version, kind FROM hub.credential WHERE owner_id = %s", studio.org)
    assert len(held) == FURTHER + 2  # the KAS login as well, which every rotation carries
    sealed_again = [
        studio.desk.record(
            studio.org_actor, kind, record_id=record_id, version=version + 1, epoch=2, author=admin,
            key=studio.org_key(2), body=PROGRAM_LOGIN if kind == KIND else kas.STORED_BODY,
        )
        for record_id, version, kind in held
    ]  # fmt: skip
    readers = [device, studio.scene.other_device, admin]
    once(
        "POST /v1/orgs/{org}/credentials/rotate (201 records and the KAS login)",
        lambda: status(_key_epoch(studio, 2, readers, sealed_again), 200),
    )
    once(
        "DELETE /v1/subscriptions/{id} (primary)",
        lambda: status(admin.browser.delete(f"/v1/subscriptions/{primary}"), 200),
    )
    return found


def test_the_routes_by_id_answer_within_100_ms_with_201_program_records(
    desk: Any, owner: Any, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert FURTHER == MAX_SUBSCRIPTIONS
    studio = _studio(desk)
    primary = _primary(studio)
    kas._stored(studio)
    with statement_budget.fixture_setup("201 records"):
        ids = _further(studio)
        _volume(studio, owner, migrated_db, primary)
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    hub = AtHub(desk, monkeypatch)
    figures = {
        **_reads(studio, hub, primary, ids[0]),
        **_writes(studio, hub, primary, ids),
        **_changes(studio, hub, primary, ids),
    }
    statements = sorted(at_hub.snapshot().statements, key=lambda item: -item.largest)
    for item in statements[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count} {item.owner}: {item.shape.text[:150]}")
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures
    assert statements
    assert all(item.largest < BOUND for item in statements)
