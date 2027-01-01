"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6): the routes of a person's subscriptions answer
within the maximum for every single call while both agent programs are full (ADR-1882 as amended on 2026-12-27: the same
limit, use and account check for both): an admin holds the primary record and `FURTHER` further ones of each program
(`agent_hub.credentials.records.MAX_SUBSCRIPTIONS` with the primary one), each released for the organization, with a
reading, a need of a login, the naming of its account and `ENDED` ended limits.

Behind them lie the records and limits of other owners of `test_org_program_subscription_timing`, each with its account
and, for an organization's, the use mirror the hub writes. Every call is measured at the hub, as is every statement
(`test_org_program_manage_timing.Routes`). Marked `timing`: it runs only in a measuring run."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.login_timing import TRIES, status
from tests.platform.hub.credentials.test_own_login_store_timing import _NAMINGS
from tests.platform.hub.github.support import Studio
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.test_org_owned import _online
from tests.platform.hub.subscriptions.test_org_owned_timing import _header_text, _raw
from tests.platform.hub.subscriptions.test_org_program_manage import (
    _ask,
    _full,
    _personal_write,
    _put,
    _studio,
    _transfer,
)
from tests.platform.hub.subscriptions.test_org_program_manage import _item as _moved
from tests.platform.hub.subscriptions.test_org_program_manage_timing import (
    _HISTORY,
    _NEEDS,
    _READINGS,
    Routes,
    _record,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND as SECOND
from tests.platform.hub.subscriptions.test_org_program_subscription_timing import (
    _OTHER_LIMITS,
    _OTHER_RECORDS,
    LIMITS,
    RECORDS,
)

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

FIRST = first_program.KIND
PROGRAMS = {FIRST: "first", SECOND: "second"}
FURTHER = 199
"""The further records of each program beside the primary one."""
ENDED = 60
"""Ended limits of every record: more than one page of its history (50)."""
_USES = """
INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
SELECT id, owner_id, false, %(orgs)s, %(now)s FROM hub.credential WHERE owner_id = %(org)s AND NOT is_primary
"""


def _own(studio: Studio, kind: str, record_id: str, version: int = 1, author: Any = None) -> dict[str, Any]:
    """A record of the admin itself, sealed under the admin's own key."""
    admin = studio.scene.admin
    record = studio.desk.record(admin, kind, record_id=record_id, version=version, author=author or admin)
    return dict(record)


def _use(studio: Studio) -> dict[str, Any]:
    return {"pool": False, "orgs": [studio.org]}


def _hold(studio: Studio, kind: str, count: int, *, primary: bool = False) -> list[str]:
    """`count` records of the admin as the hub stores them."""
    now, admin = studio.hub.clock(), studio.scene.admin
    made = [_own(studio, kind, str(uuid7())) for _ in range(count)]
    with studio.hub.pool.connection() as connection, connection.transaction():
        for record in made:
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'user', %s, %s)",
                (record["header"]["id"], admin.id, kind, _header_text(record), _raw(record["ct"]),
                 _raw(record["sig"]), now, now, primary),
            )  # fmt: skip
    return [str(record["header"]["id"]) for record in made]


def _volume(studio: Studio, owner: Any, migrated_db: Any, primary: str) -> None:
    now, admin = studio.hub.clock(), studio.scene.admin
    resets_at = format_time(now + timedelta(hours=2))
    window = {"window": "five_hour", "used_percent": 20, "resets_at": resets_at, "severity": None}
    values = {
        "now": now, "org": admin.id, "kinds": [FIRST, SECOND], "device": studio.scene.device.id, "record": primary,
        "own": limits.own_key(admin.id, "openai"), "windows": Jsonb([window]), "orgs": Jsonb([studio.org]),
    }  # fmt: skip
    with owner.transaction():
        for statement in (_READINGS, _NEEDS, _USES):
            owner.execute(statement, values)
        owner.execute(_HISTORY, {**values, "count": ENDED})
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
        owner.execute(_NAMINGS)
    tables = ("credential", "access_limit", "subscription_quota", "subscription_need", "subscription_use",
              "subscription_account")  # fmt: skip
    quiet(migrated_db, *(f"hub.{table}" for table in tables))


def _reads(studio: Studio, routes: Routes, kind: str, record_id: str) -> None:
    """What the owner and a device of the owner's organization read of the records of one program."""
    admin, client = studio.scene.admin, studio.desk.client(studio.scene.device)
    program, path = PROGRAMS[kind], f"/v1/subscriptions/{record_id}"
    routes.tries(f"GET /v1/subscriptions/{{id}} ({program})", lambda: status(admin.browser.get(path), 200))
    routes.tries(
        f"GET /v1/subscriptions/{{id}}/limits ({program})", lambda: status(admin.browser.get(f"{path}/limits"), 200)
    )
    turned = f"{path}/limits?sort=oldest"
    cursor = admin.browser.get(turned).json()["next_cursor"]
    for page in (turned, f"{turned}&cursor={cursor}"):
        routes.tries(
            f"GET /v1/subscriptions/{{id}}/limits ({program}, the oldest first)",
            lambda p=page: status(admin.browser.get(p), 200),
        )
    listed = f"/v1/device/subscriptions?owner_id={admin.id}&kind={kind}"
    assert len(client.get(listed).json()["subscriptions"]) == MAX_SUBSCRIPTIONS
    routes.tries(f"GET /v1/device/subscriptions ({program})", lambda: status(client.get(listed), 200))
    routes.tries(
        f"GET /v1/device/subscriptions/{{id}} ({program})",
        lambda: status(client.get(f"/v1/device/subscriptions/{record_id}"), 200),
    )


def _shared(studio: Studio, routes: Routes) -> None:
    """The views that name the released records: the device state with those of both programs, the owner's own views and
    a member's list."""
    client = studio.desk.client(studio.scene.device)
    shared = client.get("/v1/device/state").json()["subscriptions"]["shared"]
    named = [row["kind"] for row in shared if row["owner_id"] == studio.scene.admin.id]
    assert {kind: named.count(kind) for kind in PROGRAMS} == dict.fromkeys(PROGRAMS, FURTHER)
    routes.tries("GET /v1/device/state", lambda: status(client.get("/v1/device/state"), 200))
    for name, person in (("owner", studio.scene.admin), ("member", studio.scene.writer)):
        for path in ("/v1/me/subscriptions", "/v1/me/subscriptions/summary"):
            routes.tries(f"GET {path} ({name})", lambda p=path, who=person: status(who.browser.get(p), 200))


def _writes(studio: Studio, routes: Routes, kind: str, ids: list[str]) -> None:
    """The owner's own writes at the limit of one program: a next version with its use, a removal, a creation in its
    place and one beyond the limit."""
    admin, program = studio.scene.admin, PROGRAMS[kind]
    route = "PUT /v1/subscriptions/{id}"
    for version in range(2, 2 + TRIES):
        record = _own(studio, kind, ids[0], version)
        routes.once(
            f"{route} ({program}, with its use)",
            lambda r=record, v=version: status(_put(admin, r, v - 1, use=_use(studio)), 200),
        )
    for removed in ids[1 : 1 + TRIES]:
        beyond, made = _own(studio, kind, str(uuid7())), _own(studio, kind, str(uuid7()))
        routes.once(f"{route} ({program}, beyond the limit)", lambda r=beyond: _full(_put(admin, r, 0), program))
        routes.once(
            f"DELETE /v1/subscriptions/{{id}} ({program})",
            lambda i=removed: status(admin.browser.delete(f"/v1/subscriptions/{i}"), 200),
        )
        routes.once(
            f"{route} ({program}, creates)",
            lambda r=made: status(_put(admin, r, 0, use=_use(studio)), 200),
        )


def _logins(studio: Studio, routes: Routes, ids: list[str]) -> None:
    """A login of the second program for the person: of a new record in the place of a removed one, and one beyond the
    limit, which is refused before anybody signs in."""
    admin, device = studio.scene.admin, studio.scene.device
    route = "POST /v1/device-requests (a person's login"
    for removed in ids:
        routes.once(
            f"{route}, beyond the limit)", lambda: _full(_ask(studio, admin, str(uuid7()), org=False)[1], "second")
        )
        status(admin.browser.delete(f"/v1/subscriptions/{removed}"), 200)
        record_id = str(uuid7())
        asked: list[str] = []

        def ask(slot: str = record_id, found: list[str] = asked) -> None:
            request_id, answer = _ask(studio, admin, slot, org=False)
            status(answer, 200)
            found.append(request_id)

        routes.once(f"{route})", ask)
        record = _own(studio, SECOND, record_id, author=device)
        routes.once(
            "PUT /v1/device/subscriptions/{id} (a person's login creates)",
            lambda r=record, q=asked[0]: status(_personal_write(studio, r, 0, q), 200),
        )


def _moves(studio: Studio, routes: Routes, kind: str, ids: list[str]) -> None:
    """A further record to the organization and back to the person, each item with its use."""
    admin, program = studio.scene.admin, PROGRAMS[kind]
    start = "POST /v1/orgs/{org}/subscription-transfers"
    item = "PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}"
    for record_id in ids:
        for version, direction in ((2, "to_org"), (3, "to_user")):
            jobs: list[str] = []

            def begin(way: str = direction, moved: str = record_id, found: list[str] = jobs) -> None:
                job, answer = _transfer(studio, admin, way, moved)
                status(answer, 200)
                found.append(job)

            routes.once(f"{start} ({program}, {direction})", begin)
            to_org = direction == "to_org"
            record = _record(studio, kind, record_id, version) if to_org else _own(studio, kind, record_id, version)
            routes.once(
                f"{item} ({program}, {direction})",
                lambda r=record, v=version, j=jobs[0]: status(
                    _moved(studio, admin, j, r, v - 1, use=_use(studio)), 200
                ),
            )
        kept = "SELECT owner_id::text, is_primary FROM hub.credential WHERE id = %s"
        assert studio.rows(kept, record_id) == [(admin.id, False)]


def test_the_routes_answer_within_the_maximum_while_a_person_holds_both_programs_full(
    desk: Any, owner: Any, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert FURTHER + 1 == MAX_SUBSCRIPTIONS
    studio = _studio(desk)
    with statement_budget.fixture_setup("400 records"):
        held: dict[str, list[str]] = {}
        for kind in PROGRAMS:
            [primary] = _hold(studio, kind, 1, primary=True)
            held[kind] = _hold(studio, kind, FURTHER)
        _volume(studio, owner, migrated_db, primary)
    _online(studio, studio.scene.device)
    routes = Routes(desk, monkeypatch)
    _shared(studio, routes)
    for kind, ids in held.items():
        _reads(studio, routes, kind, ids[0])
        _writes(studio, routes, kind, ids)
        _moves(studio, routes, kind, ids[1 + TRIES : 1 + 2 * TRIES])
    _logins(studio, routes, held[SECOND][1 + 2 * TRIES : 1 + 3 * TRIES])
    routes.check()
