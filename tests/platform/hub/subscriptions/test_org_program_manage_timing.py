"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6): the routes that manage an organization's
subscriptions by their ID answer within the maximum for every single call while both agent programs are full (ADR-1882
as amended on 2026-12-24, the owner decision of a limit per program): the primary record of the second program and
`FURTHER` further ones of each program (`agent_hub.credentials.records.MAX_SUBSCRIPTIONS`), beside them the KAS login
and `COMPANY` company GitHub records - 422 records, every one a rotation of the organization's key carries.

Every record is sealed and signed as a client stores it; every subscription has a reading, a need of a login, a sealed
address and `ENDED` ended limits, the primary one under both of its access keys. Behind them lie the records and limits
of other owners of `test_org_program_subscription_timing`. Every call is measured at the hub (`AtHub`), the first
one of the list right after a restart (`_restart`) and the ones without any kept signature check included, of which the
request makes none (`_lists`), and so is every statement
(`agent_hub.http.timing`), the slowest one named per route (`Routes`). Marked `timing`: it runs only in a measuring
run."""

from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import MAX_GITHUB_RECORDS, MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.subaddress import SEALED_BYTES
from agent_hub.http import timing
from agent_hub.http.routing import EVENT_BATCH_BYTES, REQUEST_BODY_BYTES
from agent_hub.models import limits
from agent_hub.subscriptions import checks, jobs, verdict
from agent_hub.subscriptions.orgowned import MAX_PART, MAX_ROTATED, MAX_ROTATED_CHARS, MAX_UPLOAD_BYTES
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, status
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions import test_org_kas as kas
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_owned_timing import (
    AtHub,
    _header_text,
    _raw,
    _restart_without_warmed_signatures,
)
from tests.platform.hub.subscriptions.test_org_program_manage import (
    UNCHECKED,
    _ask,
    _full,
    _list,
    _login,
    _mine,
    _moved,
    _primary,
    _put,
    _sealed,
    _start,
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
from tests.platform.hub.subscriptions.test_org_rotation_parts import _finish, _upload

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

FURTHER = 200
"""The further records of each program beside the primary one."""
FIRST = first_program.KIND
COMPANY = 20
"""The company GitHub records of the organization."""
COMPANY_BODY = {"token": "company-token", "login": "company"}
ROTATIONS = 10
ENDED = 60
"""Ended limits of every record: more than one page of its history (50)."""
_V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random ID of version 7, as the contract of a limit's history wants it."""
_HISTORY = f"""
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT {_V7}, k.key, 'exhausted', %(now)s - i * interval '1 hour', NULL, %(now)s - i * interval '50 minutes',
  %(org)s, {_V7}, %(device)s, %(now)s
FROM (SELECT id::text AS key FROM hub.credential WHERE owner_id = %(org)s AND kind = ANY(%(kinds)s)
      UNION ALL SELECT %(own)s) k, generate_series(1, %(count)s) i
"""
_READINGS = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
SELECT id, owner_id, %(windows)s, false, %(now)s - interval '5 minutes', %(device)s
FROM hub.credential WHERE owner_id = %(org)s AND kind = ANY(%(kinds)s)
"""
_NEEDS = """
INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)
SELECT id, owner_id, 'token_expired', 'human_check', %(now)s, %(now)s, %(device)s
FROM hub.credential WHERE owner_id = %(org)s AND kind = ANY(%(kinds)s)
"""


class Routes:
    """The slowest single request at the hub and the slowest single statement of each route."""

    def __init__(self, desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub, self.patch = AtHub(desk, monkeypatch), monkeypatch
        self.limiter = desk.hub.app.state.hub.limiter
        self.requests: dict[str, float] = {}
        self.jobs: dict[str, float] = {}
        self.statements: dict[str, tuple[float, str]] = {}

    def once(self, name: str, call: Any) -> None:
        at_hub = timing.Timings()
        self.patch.setattr(timing, "TIMINGS", at_hub)
        self.limiter._buckets["session"].clear()  # the clock of the test stands still, so no bucket refills
        self.requests[name] = max(self.requests.get(name, 0.0), self.hub.once(call))
        for item in at_hub.snapshot().statements:
            if item.largest > self.statements.get(name, (0.0, ""))[0]:
                self.statements[name] = (item.largest, item.shape.text)

    def tries(self, name: str, call: Any) -> None:
        for _ in range(TRIES):
            self.once(name, call)

    def job(self, name: str, work: Any) -> None:
        """Work of the hub outside every request: its whole time is printed, its statements are held to the bound."""
        at_hub = timing.Timings()
        self.patch.setattr(timing, "TIMINGS", at_hub)
        started = time.perf_counter()
        work()
        self.jobs[name] = max(self.jobs.get(name, 0.0), time.perf_counter() - started)
        longest = max(at_hub.snapshot().statements, key=lambda item: item.largest)
        if longest.largest > self.statements.get(name, (0.0, ""))[0]:
            self.statements[name] = (longest.largest, longest.shape.text)

    def check(self) -> None:
        for name, seconds in {**self.requests, **self.jobs}.items():
            longest, text = self.statements[name]
            print(f"\nE-87 {name}: {seconds * 1000:.1f} ms, statement {longest * 1000:.1f} ms {text[:60]}")
        assert all(seconds < BOUND for seconds in self.requests.values()), self.requests
        assert all(longest < BOUND for longest, _text in self.statements.values()), self.statements


def _record(
    studio: Studio, kind: str, record_id: str, version: int = 1, epoch: int = 1, *, size: int = 0
) -> dict[str, Any]:
    """A record of the organization sealed by the admin under its key of `epoch`; with `size` its ciphertext holds
    exactly that many bytes (a padded body)."""
    bodies = {KIND: PROGRAM_LOGIN, FIRST: first_program._body(), kas.KAS: kas.STORED_BODY, "github": COMPANY_BODY}

    def sealed(body: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = studio.desk.record(
            studio.org_actor, kind, record_id=record_id, version=version, epoch=epoch, author=studio.scene.admin,
            key=studio.org_key(epoch), body=body,
        )  # fmt: skip
        return found

    if not size:
        return sealed(bodies[kind])
    shortest = len(_raw(sealed({**bodies[kind], "pad": ""})["ct"]))
    record = sealed({**bodies[kind], "pad": "x" * (size - shortest)})
    assert len(_raw(record["ct"])) == size
    return record


def _further(studio: Studio, kind: str, count: int) -> list[str]:
    """`count` further records of the kind sealed by the admin under epoch 1, inserted as the hub stores them."""
    now, ids = studio.hub.clock(), []
    made = [_record(studio, kind, str(uuid7())) for _ in range(count)]
    with storing(studio.hub.pool) as connection:
        for record in made:
            ids.append(str(record["header"]["id"]))
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'org', %s, false)",
                (ids[-1], studio.org, kind, _header_text(record), _raw(record["ct"]), _raw(record["sig"]), now, now),
            )
    seen(studio.hub)
    return ids


def _addresses(studio: Studio) -> None:
    """A sealed address of every subscription, as long as each one is (its bytes are random: the hub opens none)."""
    held = studio.rows(
        "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s)", studio.org, [KIND, FIRST]
    )
    with storing(studio.hub.pool) as connection:
        for (record_id,) in held:
            connection.execute(
                "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at,"
                " record_version) VALUES (%s, %s, 1, %s, 'written', %s, %s, 1)",
                (record_id, studio.org, b64u_encode(secrets.token_bytes(SEALED_BYTES)), studio.scene.admin.id,
                 studio.hub.clock()),
            )  # fmt: skip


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
        "now": now, "org": studio.org, "kind": KIND, "kinds": [KIND, FIRST], "device": studio.scene.device.id,
        "record": primary, "own": limits.own_key(studio.org, "openai"), "windows": Jsonb(windows),
    }  # fmt: skip
    with owner.transaction():
        for statement in (_READINGS, _NEEDS):
            owner.execute(statement, values)
        owner.execute(_HISTORY, {**values, "count": ENDED})
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
    _addresses(studio)
    tables = (
        "credential", "access_limit", "subscription_quota", "subscription_need", "subscription_address",
        "subscription_address_head", "subscription_use",
    )  # fmt: skip
    quiet(migrated_db, *(f"hub.{table}" for table in tables))


def _restart(studio: Studio) -> None:
    """The hub process as it serves its first request after a restart: no signature check kept but those
    `subscriptions.warm_signatures` made, which the hub waits for before it serves (`at_start`)."""
    _restart_without_warmed_signatures()
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.warm_signatures"]
    assert job.at_start
    job.run(studio.desk.hub.app.state.hub)


def _lists(studio: Studio, routes: Routes) -> None:
    """The organization's list in the form of before and as the one list of both providers (`list=one`, PR-3381), each
    plain and with every sealed record, in the two cases of ADR-1882 ("Built: a limit per program" point 7), every call
    on its own: without any kept signature check, as after a changed signing key or beyond the kept number - and once
    more while the background thread makes the checks -, and right after a restart. The request makes none of the checks
    in any of them; the thread makes each one, outside every request."""
    admin, held = studio.scene.admin, 2 * FURTHER + 1
    base = f"/v1/orgs/{studio.org}/subscriptions"
    context = studio.desk.hub.app.state.hub
    checking: list[str] = []
    real = verdict.verify_stored

    def named(*parts: Any) -> Any:
        checking.append(threading.current_thread().name)
        return real(*parts)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(verdict, "verify_stored", named)
        for query in ("", "?records=sealed", "?list=one", "?records=sealed&list=one"):
            name = f"GET /v1/orgs/{{org}}/subscriptions{query}"

            def call(q: str = query) -> None:
                status(admin.browser.get(base + q), 200)

            for _ in range(TRIES):
                _restart_without_warmed_signatures()
                routes.once(f"{name} (no kept check)", call)
                routes.once(f"{name} (while the checks are made)", call)
                checks.wait()
            assert _list(studio, query=query)["unchecked"]["count"] == 0
            assert len(checking) == TRIES * held
            assert all(thread.startswith("subscriptions-check") for thread in checking), set(checking)
            _restart(studio)
            checking.clear()
            routes.once(f"{name} (first call after a restart)", call)
            routes.tries(name, call)
            assert checking == []
    records = [UUID(row["id"]) for row in _subscriptions(studio)]
    assert len(records) == held

    def make() -> None:
        checks.later(context, UUID(studio.org), records)
        checks.wait()

    for _ in range(3):
        _restart_without_warmed_signatures()
        routes.job("subscriptions.check_signatures (401 checks, outside every request)", make)


def _subscriptions(studio: Studio) -> list[dict[str, Any]]:
    """The rows of both programs' subscriptions in the organization's list."""
    found = _list(studio)
    return [*found["subscriptions"], *(row for row in found["program_records"] if row["kind"] == KIND)]


def _reads(studio: Studio, routes: Routes, ids: dict[str, str]) -> None:
    """The list (`_lists`), what an admin and a device read of one record, and the admin's own views."""
    admin, client = studio.scene.admin, studio.desk.client(studio.scene.other_device)
    _lists(studio, routes)
    found = _list(studio, query="?records=sealed")
    rows = found["program_records"]
    assert [row["kind"] for row in rows] == [*[KIND] * (FURTHER + 1), kas.KAS]
    assert (len(found["subscriptions"]), len(found["addresses"])) == (FURTHER, 2 * FURTHER + 1)
    assert all(row["need"] is not None and row["reading"] is not None for row in rows[:-1])
    one = _list(studio, query="?records=sealed&list=one")
    assert [len(one[name]) for name in ("subscriptions", "records", "addresses")] == [2 * FURTHER + 1] * 3
    assert all(row["need"] is not None and row["reading"] is not None for row in one["subscriptions"])
    assert one["kas"]["kind"] == kas.KAS
    for name, record_id in ids.items():
        path = f"/v1/subscriptions/{record_id}"
        routes.tries(f"GET /v1/subscriptions/{{id}} ({name})", lambda p=path: status(admin.browser.get(p), 200))
        limits_name = "GET /v1/subscriptions/{id}/limits"
        routes.tries(f"{limits_name} ({name})", lambda p=path: status(admin.browser.get(f"{p}/limits"), 200))
        page = admin.browser.get(f"{path}/limits").json()
        assert (len(page["limits"]), page["next_cursor"] is None) == (50, False)
        routes.tries(
            f"{limits_name}?cursor= ({name})",
            lambda p=path, c=page["next_cursor"]: status(admin.browser.get(f"{p}/limits", params={"cursor": c}), 200),
        )
        routes.tries(
            f"GET /v1/device/subscriptions/{{id}} ({name})",
            lambda i=record_id: status(client.get(f"/v1/device/subscriptions/{i}"), 200),
        )
    listed = f"/v1/device/subscriptions?owner_id={studio.org}"
    for name, query in (("second program", f"&kind={KIND}"), ("first program", "")):
        routes.tries(f"GET /v1/device/subscriptions ({name})", lambda q=query: status(client.get(f"{listed}{q}"), 200))
    for path in ("/v1/me/subscriptions", "/v1/me/subscriptions/summary", "/v1/me/attention/summary"):
        routes.tries(f"GET {path}", lambda p=path: status(admin.browser.get(p), 200))


def _writes(studio: Studio, routes: Routes, primary: str, further: str) -> None:
    """Every write of a record of the second program by an admin and by a device, `TRIES` of each on their own."""
    admin, device = studio.scene.admin, studio.scene.device
    for version in range(2, 2 + TRIES):
        for name, record_id in (("primary", primary), ("further", further)):
            sealed = _sealed(studio, admin, record_id, version, **PROGRAM_LOGIN, name=f"Seat {version}")
            routes.once(
                f"PUT /v1/subscriptions/{{id}} ({name})",
                lambda r=sealed, v=version: status(_put(admin, r, v - 1), 200),
            )
    _online(studio, device)
    for version in range(2 + TRIES, 2 + 2 * TRIES):
        renewed = _sealed(studio, device, further, version)
        routes.once(
            "PUT /v1/device/subscriptions/{id} (a renewal)",
            lambda r=renewed, v=version: status(_write(studio, r, v - 1), 200),
        )
    for step in range(TRIES):
        version = 2 + 2 * TRIES + step
        routes.once("POST /v1/device-requests (slot)", lambda: status(_ask(studio, admin, further)[1], 200))
        request_id = _login(studio, further)
        answer = _sealed(studio, device, further, version)
        routes.once(
            "PUT /v1/device/subscriptions/{id} (a login's answer)",
            lambda r=answer, v=version, q=request_id: status(_write(studio, r, v - 1, request_id=q), 200),
        )
        request_id = _login(studio, primary)
        answer = _sealed(studio, device, primary, 2 + TRIES + step)
        routes.once(
            "PUT /v1/device/credentials/{owner}/{kind} (a login's answer, slot)",
            lambda r=answer, v=2 + TRIES + step, q=request_id: status(_store(studio, device, r, v - 1, q), 200),
        )


def _changes(studio: Studio, routes: Routes, second: list[str], first: list[str]) -> None:
    """A removal and a creation in turn at the limit of each program, by an admin and by a login, and a creation and a
    login beyond it. The primary record of the second program takes one of its places (owner order of 2026-12-27), so
    the scene, which holds what an organization filled before that order, gives one further record up for these
    calls."""
    admin, device = studio.scene.admin, studio.scene.device
    studio.execute("DELETE FROM hub.credential WHERE id = %s", second[-1])
    for step, removed in enumerate(second[1 : 1 + TRIES]):
        routes.once(
            "DELETE /v1/subscriptions/{id} (second program)",
            lambda i=removed: status(admin.browser.delete(f"/v1/subscriptions/{i}"), 200),
        )
        record_id = str(uuid7())
        if step % 2:
            request_id = _login(studio, record_id)
            sealed = _sealed(studio, device, record_id)
            routes.once(
                "PUT /v1/device/subscriptions/{id} (a login creates)",
                lambda r=sealed, q=request_id: status(_write(studio, r, 0, request_id=q), 200),
            )
        else:
            sealed = _sealed(studio, admin, record_id)
            routes.once(
                "PUT /v1/subscriptions/{id} (creates, second program)",
                lambda r=sealed: status(_put(admin, r, 0, org_id=studio.org), 200),
            )
        beyond = _sealed(studio, admin, str(uuid7()))
        routes.once(
            "PUT /v1/subscriptions/{id} (beyond the limit, second program)",
            lambda r=beyond: _full(_put(admin, r, 0, org_id=studio.org), "second"),
        )
        routes.once(
            "POST /v1/device-requests (beyond the limit)",
            lambda: _full(_ask(studio, admin, str(uuid7()))[1], "second"),
        )
    _further(studio, KIND, 1)  # the rotations carry the most records an organization can hold
    for removed in first[1 : 1 + TRIES]:
        routes.once(
            "DELETE /v1/subscriptions/{id} (first program)",
            lambda i=removed: status(admin.browser.delete(f"/v1/subscriptions/{i}"), 200),
        )
        made, beyond = (_record(studio, FIRST, str(uuid7())) for _ in range(2))
        routes.once(
            "PUT /v1/subscriptions/{id} (creates, first program)",
            lambda r=made: status(_put(admin, r, 0, org_id=studio.org), 200),
        )
        routes.once(
            "PUT /v1/subscriptions/{id} (beyond the limit, first program)",
            lambda r=beyond: _full(_put(admin, r, 0, org_id=studio.org), "first"),
        )


def _sealed_again(studio: Studio, epoch: int, sizes: list[int]) -> list[dict[str, Any]]:
    """Every record of the organization with its next version under the key of `epoch`; `sizes` holds the bytes of each
    ciphertext, empty for records as small as the scene's."""
    held = studio.rows("SELECT id::text, version, kind FROM hub.credential WHERE owner_id = %s", studio.org)
    assert len(held) == (len(sizes) or len(held))
    return [
        _record(studio, kind, record_id, version + 1, epoch, size=size)
        for (record_id, version, kind), size in zip(held, sizes or [0] * len(held), strict=True)
    ]


def _length(value: Any) -> int:
    """The bytes of a request's body as the test client writes it."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _filled(records: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The records in the fewest parts, each as full as the hub takes it: `MAX_PART` records, or the bytes of a body."""
    parts: list[list[dict[str, Any]]] = [[]]
    size = _length({"epoch": 2**31 - 1, "records": []})
    room = REQUEST_BODY_BYTES - size
    for record in records:
        length = _length(record) + 1
        if len(parts[-1]) == MAX_PART or length > room:
            parts.append([])
            room = REQUEST_BODY_BYTES - size
        parts[-1].append(record)
        room -= length
    return parts


def _even(total: int, count: int) -> list[int]:
    """`total` bytes over `count` records, as even as they go."""
    return [total // count + (index < total % count) for index in range(count)]


def _rotations(studio: Studio, routes: Routes) -> None:
    """Rotations of the organization's key over every record it can hold, `ROTATIONS` with the most ciphertext an upload
    takes (`MAX_UPLOAD_BYTES`) in the fullest bodies and `ROTATIONS` with the scene's small records in the fullest
    parts: every part and every end is timed on its own; the first part of each removes the used upload of the rotation
    before, as many records and, but for the first one, as many bytes again."""
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    count = 2 * FURTHER + COMPANY + 2  # the primary record and the KAS login beside them
    for epoch in range(2, 2 + 2 * ROTATIONS):
        largest = epoch < 2 + ROTATIONS
        sizes = _even(MAX_UPLOAD_BYTES, count) if largest else []
        parts = _filled(_sealed_again(studio, epoch, sizes))
        assert sum(map(len, parts)) == count
        if largest:
            assert _length({"epoch": epoch, "records": parts[0]}) > 0.98 * REQUEST_BODY_BYTES
        else:
            assert len(parts[0]) == MAX_PART
        volume = f"{count} records, {'4 MiB' if largest else 'small'}"
        rotation = str(uuid7())
        for part in parts:
            routes.once(
                f"POST /v1/orgs/{{org}}/credentials/rotations/{{id}}/records ({volume})",
                lambda e=epoch, r=part, i=rotation: status(_upload(studio, i, r, e), 200),
            )
        if largest:
            [(held,)] = studio.rows(
                "SELECT sum(octet_length(ct)) FROM hub.org_rotation_record WHERE rotation_id = %s", rotation
            )
            assert held == MAX_UPLOAD_BYTES
        routes.once(
            f"POST /v1/orgs/{{org}}/credentials/rotations/{{id}}/finish ({volume})",
            lambda e=epoch, i=rotation: status(_finish(studio, i, e, readers=readers), 200),
        )
        assert studio.org_epoch() == epoch


def _rotations_at_once(studio: Studio, routes: Routes, owner: Any) -> None:
    """Rotations in one request with the most records it takes (`MAX_ROTATED`): the records the scene holds once those
    of the first program and the further ones of the second beyond that number are gone; `ROTATIONS` of them with the
    scene's small records and `ROTATIONS` with the most ciphertext it takes (`MAX_ROTATED_CHARS`). A body near the
    bytes the route takes (`EVENT_BATCH_BYTES`) is refused for its ciphertext, names the parts and changes nothing."""
    owner.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s", (studio.org, FIRST))
    [(held,)] = studio.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", studio.org)
    owner.execute(
        "DELETE FROM hub.credential WHERE id IN (SELECT id FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " AND NOT is_primary ORDER BY id LIMIT %s)",
        (studio.org, KIND, held - MAX_ROTATED),
    )
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    first = 2 + 2 * ROTATIONS
    route = "POST /v1/orgs/{org}/credentials/rotate"
    for epoch in range(first, first + 2 * ROTATIONS):
        largest = epoch >= first + ROTATIONS
        sizes = [MAX_ROTATED_CHARS // MAX_ROTATED // 4 * 3] * MAX_ROTATED if largest else []
        sealed_again = _sealed_again(studio, epoch, sizes)
        assert len(sealed_again) == MAX_ROTATED
        if largest:
            assert 0.99 * MAX_ROTATED_CHARS < sum(len(record["ct"]) for record in sealed_again) <= MAX_ROTATED_CHARS
        routes.once(
            f"{route} ({MAX_ROTATED} records, {'1 MiB' if largest else 'small'})",
            lambda e=epoch, r=sealed_again: status(_key_epoch(studio, e, readers, r), 200),
        )
    beyond = studio.org_epoch() + 1
    wraps = [studio.wrap(studio.scene.admin, beyond, reader) for reader in readers]
    # what the body still takes beside the small records without their ciphertext, in base64url
    bare = [{**record, "ct": ""} for record in _sealed_again(studio, beyond, [])]
    left = EVENT_BATCH_BYTES - _length({"epoch": beyond, "wraps": wraps, "records": bare})
    much = _sealed_again(studio, beyond, [left // MAX_ROTATED // 4 * 3] * MAX_ROTATED)
    body = _length({"epoch": beyond, "wraps": wraps, "records": much})
    assert 0.99 * EVENT_BATCH_BYTES < body <= EVENT_BATCH_BYTES

    def refused() -> None:
        answer = _key_epoch(studio, beyond, readers, much)
        assert (answer.status_code, answer.json().get("detail")) == (400, {"reason": "rotation_in_parts"}), answer.text

    routes.tries(f"{route} ({MAX_ROTATED} records, 4 MiB, refused)", refused)
    assert studio.org_epoch() == beyond - 1


def _rotations_refused(studio: Studio, routes: Routes) -> None:
    """A rotation with more records than one organization can hold is refused for their count alone, with one too many
    and with a body near the bytes the route takes (`EVENT_BATCH_BYTES`), and changes nothing."""
    admin, epoch = studio.scene.admin, studio.org_epoch() + 1
    url = f"/v1/orgs/{studio.org}/credentials/rotate"
    wraps = [studio.wrap(admin, epoch, admin)]

    def refused(count: int) -> None:
        body = {"epoch": epoch, "wraps": wraps, "records": [{}] * count}
        answer = admin.browser.post(url, json=body, extensions=UNCHECKED)
        assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": ["/records"]}), answer.text

    for count in (2 * FURTHER + COMPANY + 3, 1_000_000):
        routes.tries(f"POST /v1/orgs/{{org}}/credentials/rotate ({count} records, refused)", lambda n=count: refused(n))
    assert studio.org_epoch() == epoch - 1


def _transfers(studio: Studio, routes: Routes, first: list[str]) -> None:
    """A transfer to the organization while the second program is full: refused at the first program's limit, started
    and moved with one place left; a move takes that place, so the next one needs a removal."""
    admin = studio.scene.admin
    for removed in first[1 + TRIES : 1 + 2 * TRIES]:
        mine = _mine(studio)
        started = "POST /v1/orgs/{org}/subscription-transfers"
        routes.once(f"{started} (beyond the limit)", lambda m=mine: _full(_start(studio, m)[1], "first"))
        status(admin.browser.delete(f"/v1/subscriptions/{removed}"), 200)
        jobs: list[str] = []

        def start(record_id: str = mine, found: list[str] = jobs) -> None:
            job, answer = _start(studio, record_id)
            status(answer, 200)
            found.append(job)

        routes.once(started, start)
        routes.once(
            "PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}",
            lambda j=jobs[0], m=mine: status(_moved(studio, j, m), 200),
        )


def test_the_routes_answer_within_the_maximum_while_both_programs_are_full(
    desk: Any, owner: Any, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (FURTHER, COMPANY) == (MAX_SUBSCRIPTIONS, MAX_GITHUB_RECORDS)
    studio = _studio(desk)
    primary = _primary(studio)
    kas._stored(studio)
    with statement_budget.fixture_setup("422 records"):
        second, first = _further(studio, KIND, FURTHER), _further(studio, FIRST, FURTHER)
        _further(studio, "github", COMPANY)
        _volume(studio, owner, migrated_db, primary)
    routes = Routes(desk, monkeypatch)
    _reads(studio, routes, {"primary": primary, "second program": second[0], "first program": first[0]})
    _writes(studio, routes, primary, second[0])
    _changes(studio, routes, second, first)
    _rotations(studio, routes)
    _rotations_refused(studio, routes)
    _transfers(studio, routes, first)
    _rotations_at_once(studio, routes, owner)
    routes.once(
        "DELETE /v1/subscriptions/{id} (primary)",
        lambda: status(studio.scene.admin.browser.delete(f"/v1/subscriptions/{primary}"), 200),
    )
    routes.check()
