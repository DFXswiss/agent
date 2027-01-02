"""ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per organization", through the real
hub: an organization's subscriptions of the second agent program are managed by their record ID like its first-program
ones (ADR-1892) - read, renamed, logged out, removed, logged in, renewed and listed -, and the switch
`org_program_subscriptions` guards the creation of a further one alone.

The primary record is made by a login on a device as before (`_primary`), a further one by an admin's client
(`_created`) or by a login that names its ID (`_login`). Every other case of the primary record stays in
`test_org_program_subscription.py`, which is unchanged but for the longer rows of the list."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials import records
from agent_hub.credentials.given import KINDS, Given
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device.features import OWN_WORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.errors import HubError
from agent_hub.features import MULTI_AGENT, ORG_PROGRAM_SUBSCRIPTIONS, ORG_SUBSCRIPTIONS, Switches
from agent_hub.health import subscriptions as health_subscriptions
from agent_hub.models import limits
from agent_hub.orgs.logs import platform_state
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from agent_hub.subscriptions import checks, refusals, verdict
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscription_addresses import SEALED, org_address, own_address
from tests.platform.hub.subscriptions import test_org_kas as kas
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_records as persons
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.subscriptions.test_org_owned import _first_key, _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_program_subscription import (
    OWNER_RELATIONS,
    _concurrent,
    _expire,
    _own,
    _put_item,
    _store,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import _login as _primary_login
from tests.platform.hub.subscriptions.test_org_program_subscription import _start as _starting
from tests.platform.hub.usage.support import window
from tests.platform.hub.walking import walk
from tests.platform.kind_cases import body_of, each_kind

KIND = "openai_subscription"
Json = dict[str, Any]
UNCHECKED = {"contract": False}
"""A request the harness does not check against its contract (`tests/platform/hub/conftest.py`)."""


@contextmanager
def _without(desk: Any, *off: str) -> Iterator[None]:
    """The hub with the features `off` switched off and every other one as it runs."""
    state = desk.hub.app.state
    original = state.hub
    switches = original.config.features
    changed = Switches(switches.environment, switches.on - set(off))
    state.hub = replace(original, config=replace(original.config, features=changed))
    try:
        yield
    finally:
        state.hub = original


def _studio(desk: Any) -> Studio:
    """The scene with the organization's first key, both devices of it running the program's login and keeping its
    records by their ID."""
    studio = Studio(desk)
    _first_key(studio)
    for device in (studio.scene.device, studio.scene.other_device):
        program_device(desk, device)
        _announce(studio, device)
    return studio


def _announce(studio: Studio, device: Any, *features: str) -> None:
    studio.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s",
        list(features or (PROGRAM_RECORDS, PROGRAM_PERSONAL)),
        device.id,
    )


def _sealed(studio: Studio, author: Any, record_id: str, version: int = 1, **body: Any) -> Json:
    epoch = studio.org_epoch()
    return studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=record_id,
        version=version,
        epoch=epoch,
        author=author,
        key=studio.org_key(epoch),
        body=body or PROGRAM_LOGIN,
    )


def _put(person: Any, record: Json, expected: int, **extra: Any) -> Any:
    body = {"record": record, "expected_version": expected, **extra}
    return person.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)


def _created(studio: Studio, author: Any = None) -> str:
    """A further record an admin's client stored for the organization."""
    author = author or studio.scene.admin
    record_id = str(uuid7())
    stored = _put(author, _sealed(studio, author, record_id), 0, org_id=studio.org)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    return record_id


def _primary(studio: Studio) -> str:
    """The organization's primary record, stored by a login on the scene's device as before."""
    record_id = str(uuid7())
    record = _sealed(studio, studio.scene.device, record_id)
    stored = _store(studio, record, 0, request_id=_primary_login(studio, studio.scene.admin))
    assert stored.status_code == 200, stored.text
    return record_id


def _ask(studio: Studio, sender: Any, slot: str | None, device: Any = None, *, org: bool = True, **body: Any) -> Any:
    """`POST /v1/device-requests` of a `program.login` that names the subscription `slot`; the request's ID beside."""
    device = device or studio.scene.device
    sealed = {**LOGIN_BODY, **({"owner": studio.org} if org else {}), **body}
    if slot is not None:
        sealed["subscription_id"] = slot
    envelope = studio.desk.request(sender, device, "program.login", body=sealed)
    sent: Json = {"envelope": envelope}
    if org:
        sent["org_id"] = studio.org
    if slot is not None:
        sent["slot"] = slot
    return str(envelope["header"]["id"]), sender.browser.post("/v1/device-requests", json=sent)


def _login(studio: Studio, slot: str, device: Any = None) -> str:
    request_id, answer = _ask(studio, studio.scene.admin, slot, device)
    assert answer.status_code == 200, answer.text
    return str(request_id)


def _write(studio: Studio, record: Json, expected: int, device: Any = None, **extra: Any) -> Any:
    """`PUT /v1/device/subscriptions/{id}` of a device for the organization."""
    body = {"owner_id": studio.org, "record": record, "expected_version": expected, **extra}
    client = studio.desk.client(device or studio.scene.device)
    return client.put(f"/v1/device/subscriptions/{record['header']['id']}", json=body)


def _list(studio: Studio, person: Any = None, query: str = "") -> Json:
    seen(studio.hub)
    answer = (person or studio.scene.admin).browser.get(f"/v1/orgs/{studio.org}/subscriptions{query}")
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _held(studio: Studio) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT id::text, is_primary, version FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " ORDER BY is_primary DESC, id",
        studio.org,
        KIND,
    )


def _refused(answer: Any, code: int, error: str, pointer: str | None = None) -> None:
    assert (answer.status_code, answer.json()["error"]) == (code, error), answer.text
    if pointer is not None:
        assert answer.json()["detail"]["pointers"] == [pointer], answer.text


# --- the admins' routes by ID --------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_created, _primary])
def test_every_admin_renames_logs_out_and_removes_each_record(desk: Any, make: Any) -> None:
    """The further record and the primary one alike: a second admin reads it, gives it a name and a note, logs it out
    (the record without a token) and removes it; each write is a next version of the same record, and its mark
    stays."""
    studio = _studio(desk)
    other = studio.promote(studio.scene.writer)
    record_id = make(studio)
    primary = make is _primary
    read = other.browser.get(f"/v1/subscriptions/{record_id}")
    assert read.status_code == 200, read.text
    assert (read.json()["owner_id"], read.json()["primary"]) == (studio.org, primary)
    renamed = _sealed(studio, other, record_id, 2, **PROGRAM_LOGIN, name="Seat 2", note="for reviews")
    assert _put(other, renamed, 1).json() == {"version": 2}
    assert _put(other, renamed, 1).json() == {"version": 2}  # an idempotent repeat
    stale = _sealed(studio, other, record_id, 2, **PROGRAM_LOGIN, name="Seat 3")
    _refused(_put(other, stale, 1), 409, "version_conflict")
    logged_out = _sealed(studio, other, record_id, 3, relogin="logged_out", name="Seat 2")
    assert _put(other, logged_out, 2).json() == {"version": 3}
    assert _held(studio) == [(record_id, primary, 3)]
    assert studio.scene.admin.browser.get(f"/v1/subscriptions/{record_id}").json()["record"] == logged_out
    removed = other.browser.delete(f"/v1/subscriptions/{record_id}")
    assert (removed.status_code, removed.json()) == (200, {"kind": KIND})
    assert _held(studio) == []
    assert other.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 404
    actions = studio.rows(
        "SELECT action, detail->>'kind', detail->>'owner_kind', org_id::text FROM hub.audit WHERE target_id = %s"
        " AND actor_id = %s AND action LIKE 'credential.%%' ORDER BY seq",
        record_id,
        other.id,
    )
    assert actions == [
        ("credential.put", KIND, "org", studio.org),
        ("credential.put", KIND, "org", studio.org),
        ("credential.delete", KIND, "org", studio.org),
    ]


@pytest.mark.parametrize("make", [_created, _primary])
def test_nobody_but_an_admin_of_the_organization_manages_a_record(desk: Any, make: Any) -> None:
    """A member, a person of no organization and an admin of another organization get `404 not_found` for every read
    and the removal, and their write of the record is refused; nobody creates one for an organization it does not
    administer."""
    studio = _studio(desk)
    scene = studio.scene
    record_id = make(studio)
    elsewhere = str(uuid7())
    studio.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, now(), 0, 'h')",
        elsewhere,
        scene.wg,
        scene.stranger.id,
    )
    studio.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
        " VALUES (%s, %s, 'user', 'admin', 0, true)",
        elsewhere,
        scene.stranger.id,
    )
    for person in (scene.writer, scene.reader, scene.stranger):
        assert person.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
        assert person.browser.get(f"/v1/subscriptions/{record_id}/limits").status_code == 404
        assert person.browser.get(f"/v1/orgs/{studio.org}/subscriptions").status_code == 404
        assert person.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 404
        assert _put(person, _sealed(studio, person, record_id, 2), 1).status_code == 400
        _refused(_put(person, _sealed(studio, person, str(uuid7())), 0, org_id=studio.org), 403, "forbidden")
        assert _ask(studio, person, str(uuid7()))[1].status_code in (403, 404)
    assert _held(studio) == [(record_id, make is _primary, 1)]
    # a former admin has no access either
    admin = studio.promote(scene.writer)
    assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 200
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, admin.id
    )
    assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 404


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_a_persons_own_records_are_managed_by_id(desk: Any, kind: str) -> None:
    """The routes by ID know a person's own records of both programs by one rule (owner order of 2026-12-27): the
    primary one is read and removed there and, without a use, written through its own route alone, a new one is stored
    as a further one with its use, and nobody else reads it."""
    studio = _studio(desk)
    admin, writer = studio.scene.admin, studio.scene.writer
    login = PROGRAM_LOGIN if kind == KIND else first_program._body()
    primary = studio.desk.record(admin, kind, body=login)
    assert studio.desk.put(admin, primary, 0).status_code == 200
    own = str(primary["header"]["id"])
    assert admin.browser.get(f"/v1/subscriptions/{own}").json() == {
        "owner_id": admin.id, "primary": True, "record": primary,
    }  # fmt: skip
    mine = studio.desk.record(admin, kind, record_id=own, version=2, body=login)
    _refused(_put(admin, mine, 1), 403, "forbidden")
    use = {"pool": False, "orgs": [studio.org]}
    further = str(uuid7())
    new = studio.desk.record(admin, kind, record_id=further, body={**login, "use": use})
    assert _put(admin, new, 0, use=use).json() == {"version": 1}
    assert admin.browser.get(f"/v1/subscriptions/{further}").json() == {
        "owner_id": admin.id, "primary": False, "record": new,
    }  # fmt: skip
    mirrored = "SELECT owner_id::text, pool, orgs FROM hub.subscription_use WHERE credential_id = %s"
    assert studio.rows(mirrored, further) == [(admin.id, False, [studio.org])]
    assert writer.browser.get(f"/v1/subscriptions/{further}").status_code == 404
    assert writer.browser.delete(f"/v1/subscriptions/{further}").status_code == 404
    assert admin.browser.get(f"/v1/subscriptions/{further}/limits").status_code == 200
    for record_id in (further, own):
        assert admin.browser.delete(f"/v1/subscriptions/{record_id}").json() == {"kind": kind}
        assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404


def test_an_id_of_one_program_is_no_free_id_of_the_other(desk: Any) -> None:
    studio = _studio(desk)
    admin = studio.scene.admin
    _own(studio, admin)
    first = first_program._created(studio)
    assert _put(admin, _sealed(studio, admin, first, 2), 1).json()["error"] == "id_conflict"
    assert admin.browser.get(f"/v1/me/credentials/{KIND}").status_code == 200


def test_the_store_creates_no_record_with_create_off(desk: Any) -> None:
    """`records.put_identity`, whatever a route admits: a new record of a person or an organization is a further one,
    and with `create` off a record that is gone is not written again."""
    studio = _studio(desk)
    admin = studio.scene.admin
    key = admin.identity.sig_public()
    author = records.Author(id=UUID(admin.id), kind="user", sig_public=key)

    def put(owner: records.Owner, record: Json, **options: Any) -> None:
        with storing(studio.hub.pool) as connection:
            records.put_identity(
                connection,
                owner=owner,
                record_id=UUID(record["header"]["id"]),
                record=record,
                expected_version=0,
                author=author,
                now=studio.hub.clock(),
                root_key=studio.hub.config.platform_root_key,
                kind=KIND,
                org_subscriptions=True,
                given=Given(address=(1, SEALED)),
                **options,
            )

    person = records.Owner(UUID(admin.id), records.USER)
    mine = studio.desk.record(admin, KIND, record_id=str(uuid7()), body=PROGRAM_LOGIN)
    with pytest.raises(HubError, match="forbidden"):
        put(person, mine, create=False)
    put(person, mine)
    assert _mark(studio, mine["header"]["id"]) == [(admin.id, "user", False, 1)]
    organization = records.Owner(UUID(studio.org), records.ORG)
    with pytest.raises(HubError, match="forbidden"):
        put(organization, _sealed(studio, admin, str(uuid7())), create=False)
    assert _held(studio) == []


# --- the switch ----------------------------------------------------------------------------------------------------


def test_the_switch_guards_the_creation_alone(desk: Any) -> None:
    """Off, no route stores a new further record - an admin's client, a device's login write and a login request for a
    new one are refused -, and everything else of the stored ones works: the list, a new name, a new login, the
    renewal, the logout and the removal, also of the primary record, which is created as before."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _online(studio, device)
    stored = _created(studio)
    begun, asked = str(uuid7()), None
    asked = _login(studio, begun)
    with _without(desk, ORG_PROGRAM_SUBSCRIPTIONS):
        fresh = _sealed(studio, admin, str(uuid7()))
        _refused(_put(admin, fresh, 0, org_id=studio.org), 400, "request_invalid", "/record/header/kind")
        _refused(_ask(studio, admin, str(uuid7()))[1], 400, "request_invalid", "/slot")
        # a login begun while the switch was on stores no new record any more
        _refused(_write(studio, _sealed(studio, device, begun), 0, request_id=asked), 403, "forbidden")
        _refused(_write(studio, _sealed(studio, device, str(uuid7())), 0), 403, "forbidden")
        assert _held(studio) == [(stored, False, 1)]
        assert _put(admin, _sealed(studio, admin, stored, 2, **PROGRAM_LOGIN, name="Seat"), 1).status_code == 200
        login = _write(studio, _sealed(studio, device, stored, 3), 2, request_id=_login(studio, stored))
        assert login.json() == {"version": 3}, login.text
        assert _write(studio, _sealed(studio, device, stored, 4), 3).json() == {"version": 4}
        primary = _primary(studio)
        assert [row["id"] for row in _list(studio)["program_records"]] == [primary, stored]
        assert _put(admin, _sealed(studio, admin, stored, 5, relogin="logged_out"), 4).status_code == 200
        for record_id in (stored, primary):
            assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
        assert _held(studio) == []
    assert _created(studio)


def test_without_the_second_program_its_records_are_unknown_and_can_be_removed(desk: Any) -> None:
    """`multi_agent` off: a read by ID is `404`, a write `403`, a device's list of the kind is empty and still clears
    the notice, and an admin removes the record all the same. `org_subscriptions` off: nothing of it exists, as for the
    first program."""
    studio = _studio(desk)
    admin, device, other = studio.scene.admin, studio.scene.device, studio.scene.other_device
    record_id = _created(studio)
    noticed = "SELECT count(*) FROM hub.credential_notice WHERE device_id = %s AND kind = %s"
    listing = f"/v1/device/subscriptions?owner_id={studio.org}&kind={KIND}"
    with _without(desk, ORG_SUBSCRIPTIONS):
        assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
        assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 404
    with _without(desk, MULTI_AGENT):
        assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
        assert admin.browser.get(f"/v1/subscriptions/{record_id}/limits").status_code == 404
        assert _put(admin, _sealed(studio, admin, record_id, 2), 1).status_code == 403
        assert _write(studio, _sealed(studio, device, record_id, 2), 1).status_code == 403
        assert desk.client(device).get(f"/v1/device/subscriptions/{record_id}").status_code == 404
        assert studio.rows(noticed, other.id, KIND) == [(1,)]
        assert desk.client(other).get(listing).json() == {"subscriptions": []}
        assert studio.rows(noticed, other.id, KIND) == [(0,)]
        # the answer names what was removed, which no read tells now: a client names the right provider's page
        assert admin.browser.delete(f"/v1/subscriptions/{record_id}").json() == {"kind": KIND}
    assert _held(studio) == []


# --- what waits for an admin ---------------------------------------------------------------------------------------


def _need(studio: Studio, record_id: str, blocker: str | None) -> None:
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_refused', %s, %s, %s, %s)",
        record_id,
        studio.org,
        blocker,
        now,
        now,
        studio.scene.device.id,
    )


def _waits(studio: Studio, admin: Any, *, programs: bool = True) -> tuple[list[str], int, int]:
    """What waits for an admin: the list (`owner_requests`), the tile and the health check of the organization."""
    found = _list(studio, admin)["owner_requests"]
    tile = admin.browser.get("/v1/me/attention/summary").json()["subscription_requests"]
    with studio.hub.pool.connection() as connection:
        platform = platform_state(connection, studio.hub.config.platform_root_key)
        now = studio.hub.clock()
        state = health_subscriptions.compute(connection, UUID(studio.org), now, platform, programs=programs)
    assert state is not None
    assert found["count"] == len(found["subscriptions"])
    return sorted(found["subscriptions"]), tile, state.body()["waiting"]


def test_a_record_that_waits_for_a_login_is_listed_to_every_admin(desk: Any) -> None:
    """The primary record and a further one wait like the first program's (ADR-1892): `owner_requests` names them, the
    tile "Needs a decision" and the health check count the same ones. One that does not verify and one a device can help
    itself with are not among them, and while `multi_agent` is off, when nobody can log one in, none is."""
    studio = _studio(desk)
    admin = studio.promote(studio.scene.writer)
    primary, further, handled, forged = _primary(studio), _created(studio), _created(studio), _created(studio)
    mine = first_program._created(studio)
    assert _waits(studio, admin) == ([], 0, 0)
    for record_id in (primary, further, forged, mine):
        _need(studio, record_id, "manual")
    _need(studio, handled, None)
    studio.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", bytes(64), forged)
    assert _waits(studio, admin) == (sorted([primary, further, mine]), 3, 3)
    with _without(desk, MULTI_AGENT):
        assert _waits(studio, admin, programs=False) == ([mine], 1, 1)
    studio.execute("DELETE FROM hub.subscription_need WHERE owner_id = %s", studio.org)
    assert _waits(studio, admin) == ([], 0, 0)


def _checking_threads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of the thread of every signature check the hub really makes from now on, with no check kept."""
    names: list[str] = []
    real = verdict.verify_stored

    def named(header: Any, ct: bytes, sig: bytes, key: bytes) -> Any:
        names.append(threading.current_thread().name)
        return real(header, ct, sig, key)

    monkeypatch.setattr(verdict, "verify_stored", named)
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    return names


def _asked(studio: Studio, query: str = "") -> tuple[list[str], list[str]]:
    """The records the list names as waiting and those it names as not checked yet."""
    found = _list(studio, query=query)
    for name in ("owner_requests", "unchecked"):
        assert found[name]["count"] == len(found[name]["subscriptions"])
    return sorted(found["owner_requests"]["subscriptions"]), sorted(found["unchecked"]["subscriptions"])


@pytest.mark.parametrize("query", ["", "?records=sealed", "?list=one", "?records=sealed&list=one"])
def test_the_list_checks_no_signature_in_its_request(desk: Any, monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    """ADR-1882, "Built: a limit per program" point 7: without a kept check the list names the records of both programs
    as not checked yet and none as waiting; the background thread alone makes the checks, and the next read names the
    ones that verify as waiting and the forged one nowhere. The tile beside it still checks itself, as before."""
    studio = _studio(desk)
    primary, further, forged = _primary(studio), _created(studio), _created(studio)
    mine = first_program._created(studio)
    held = sorted([primary, further, forged, mine])
    for record_id in held:
        _need(studio, record_id, "manual")
    studio.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", bytes(64), forged)
    threads = _checking_threads(monkeypatch)
    assert _asked(studio, query) == ([], held)
    checks.wait()
    assert len(threads) == len(held)
    assert all(name.startswith("subscriptions-check") for name in threads), threads
    waiting = sorted([primary, further, mine])
    assert _asked(studio, query) == (waiting, [])
    assert len(threads) == len(held)
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    tile = studio.scene.admin.browser.get("/v1/me/attention/summary").json()
    assert tile["subscription_requests"] == len(waiting)
    assert not any(name.startswith("subscriptions-check") for name in threads[len(held) :])
    assert len(threads) == 2 * len(held)


def test_the_checks_are_handed_over_once_the_answer_is_sent(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The thread never shares the interpreter with the request that names the records: the hand-over comes after the
    last byte of the answer, so also after the record of the read."""
    studio = _studio(desk)
    record_id = _created(studio)
    _checking_threads(monkeypatch)
    events: list[Any] = []
    stack = desk.hub.app.middleware_stack

    async def watched(scope: Any, receive: Any, send: Any) -> None:
        async def sent(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                events.append("sent")

        await stack(scope, receive, sent)

    monkeypatch.setattr(desk.hub.app, "middleware_stack", watched)
    monkeypatch.setattr(checks, "later", lambda _context, org, found: events.append((org, found)))
    assert _asked(studio) == ([], [record_id])
    assert events == ["sent", (UUID(studio.org), [UUID(record_id)])]


def test_the_list_checks_none_after_a_changed_key_and_beyond_the_kept_checks(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two cases a restart does not explain: an author whose signing key is another one now, and more records than
    the hub keeps checks of. In both the list names the records as not checked yet, the thread checks them, and the
    next read knows the outcome: under a key that did not sign them they verify no more, so none waits."""
    studio = _studio(desk)
    held = sorted([_created(studio), first_program._created(studio)])
    for record_id in held:
        _need(studio, record_id, "manual")
    threads = _checking_threads(monkeypatch)
    _asked(studio)
    checks.wait()
    assert _asked(studio) == (held, [])
    with monkeypatch.context() as changed:
        other = studio.scene.reader.identity.sig_public()
        changed.setattr(verdict, "_author_key", lambda *_args: other)
        assert _asked(studio) == ([], held)
        checks.wait()
        assert _asked(studio) == ([], [])
    assert _asked(studio) == (held, [])
    # two later checks of other records push both out of the ones kept
    monkeypatch.setattr(verdict, "SIGNED_KEPT", len(held))
    for index in range(len(held)):
        verdict.keep("another record", b"ct", bytes([index]), b"k" * 32, 1)
    assert _asked(studio) == ([], held)
    checks.wait()
    assert _asked(studio) == (held, [])
    assert all(name.startswith("subscriptions-check") for name in threads), threads
    assert len(threads) == 3 * len(held)


def test_a_check_that_fails_leaves_its_records_named_and_is_made_after_the_next_read(
    desk: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure of the thread is logged and never taken for a verdict: the records stay named as not checked yet, and
    the read that names them hands them over again."""
    studio = _studio(desk)
    record_id = _created(studio)
    _need(studio, record_id, "manual")
    _checking_threads(monkeypatch)
    with monkeypatch.context() as broken:

        def unreadable(*_args: Any) -> Any:
            raise RuntimeError("no platform state")

        broken.setattr(verdict, "platform_state", unreadable)
        assert _asked(studio) == ([], [record_id])
        checks.wait()
        assert "subscriptions.check_signatures platform_unreadable error=RuntimeError" in caplog.text

        def closed() -> Any:
            raise RuntimeError("no connection")

        assert verdict.check(closed, b"", UUID(studio.org), [UUID(record_id)]) == 0
        assert "subscriptions.check_signatures page_failed error=RuntimeError" in caplog.text
    assert _asked(studio) == ([], [record_id])
    checks.wait()
    assert _asked(studio) == ([record_id], [])


def test_a_hand_over_the_thread_does_not_take_is_made_again_by_the_next_read(
    desk: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The work never starts, so nothing of it gives the organization free: the hand-over does it itself and logs the
    failure, the answer is sent as before, and the next read hands the records over again."""
    studio = _studio(desk)
    record_id = _created(studio)
    _need(studio, record_id, "manual")
    threads = _checking_threads(monkeypatch)

    def refused(*_args: Any) -> Any:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as broken:
        broken.setattr(checks, "_worker", SimpleNamespace(submit=refused))
        assert _asked(studio) == ([], [record_id])
        logged = f"subscriptions.check_signatures hand_over_failed owner={studio.org} error=RuntimeError"
        assert logged in caplog.text
    assert UUID(studio.org) not in checks._open
    assert _asked(studio) == ([], [record_id])
    checks.wait()
    assert _asked(studio) == ([record_id], [])
    assert len(threads) == 1


def test_the_checks_come_in_small_pages_with_a_pause_and_one_hand_over_per_organization(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread gives the requests beside it way between its pages, and it takes one hand-over of an organization at
    a time; after a closed pool it does nothing."""
    studio = _studio(desk)
    held = [UUID(_created(studio)) for _ in range(3)]
    context = studio.desk.hub.app.state.hub
    org, pauses = UUID(studio.org), list[float]()
    monkeypatch.setattr(verdict, "CHECK_PAGE", 2)
    threads = _checking_threads(monkeypatch)
    root = context.config.platform_root_key
    assert verdict.check(lambda: transaction(context.pool), root, org, held, sleep=pauses.append) == len(held)
    assert (pauses, len(threads)) == ([verdict.CHECK_PAUSE_SECONDS], len(held))
    begun, release = threading.Event(), threading.Event()
    made: list[Any] = []

    def held_up(_connect: Any, _root: bytes, owner: UUID, found: Any) -> int:
        begun.set()
        release.wait(10)
        made.append((owner, found))
        return 0

    monkeypatch.setattr(verdict, "check", held_up)
    checks.later(context, org, [])
    checks.later(context, org, held)
    assert begun.wait(10)
    checks.later(context, org, held[:1])
    release.set()
    checks.wait()
    assert made == [(org, held)]
    checks.make(SimpleNamespace(pool=SimpleNamespace(closed=True)), org, held)
    assert len(made) == 1


def test_the_contract_takes_every_record_that_can_wait() -> None:
    """`owner_requests`, `unchecked` and the one list can name every subscription an organization holds: the further
    ones of both programs up to their limit and the primary one of the second program."""
    contract = Path(__file__).resolve().parents[4] / "contracts" / "api" / "org-subscriptions.response.json"
    named = json.loads(contract.read_text(encoding="utf-8"))["properties"]
    most = 2 * records.MAX_SUBSCRIPTIONS + 1
    for name in ("owner_requests", "unchecked"):
        found = named[name]["properties"]
        assert (found["count"]["maximum"], found["subscriptions"]["maxItems"]) == (most, most)
    # and so can the one list of both and its sealed records (PR-3381)
    assert max(form["maxItems"] for form in named["subscriptions"]["anyOf"]) == most
    assert named["records"]["maxItems"] == most


def test_the_contract_names_the_addresses_of_every_record_a_person_can_hold() -> None:
    """`own_addresses` of `GET /v1/me/subscriptions` names every record of a person, at most `MAX_SUBSCRIPTIONS`
    of each program with the primary one, and so does the one list; `subscriptions` without `list=one` names those of
    the first program only."""
    contract = Path(__file__).resolve().parents[4] / "contracts" / "api" / "subscriptions-list.response.json"
    named = json.loads(contract.read_text(encoding="utf-8"))["properties"]
    everything = records.MAX_SUBSCRIPTIONS * len(KINDS)
    before, one = (form["maxItems"] for form in named["subscriptions"]["anyOf"])
    # the bound of the one list also covers an owner of 200 further records beside a primary one (PR-3381)
    assert everything <= named["own_addresses"]["maxItems"] == one
    assert before == records.MAX_SUBSCRIPTIONS


def test_the_request_names_the_record_its_login_wrote(desk: Any) -> None:
    """`subscription_id` of a `program.login`'s view: null until the device stored the login, then the record - the
    further one the request named and the primary one it did not name -, so the admin's client compares exactly that one
    with the others (ADR-1882 point 8); a request of another kind has no such field."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device

    def named(request_id: str) -> Any:
        return admin.browser.get(f"/v1/device-requests/{request_id}").json()["subscription_id"]

    first = _primary_login(studio, admin)
    assert named(first) is None
    primary = _sealed(studio, device, str(uuid7()))
    assert _store(studio, primary, 0, request_id=first).status_code == 200
    assert named(first) == primary["header"]["id"]
    further = str(uuid7())
    second = _login(studio, further)
    assert named(second) is None
    assert _write(studio, _sealed(studio, device, further), 0, request_id=second).status_code == 200
    assert (named(first), named(second)) == (primary["header"]["id"], further)
    envelope = studio.desk.request(admin, device, "credential.check", body={"kind": "claude_subscription"})
    assert admin.browser.post("/v1/device-requests", json={"envelope": envelope}).status_code == 200
    view = admin.browser.get(f"/v1/device-requests/{envelope['header']['id']}").json()
    assert "subscription_id" not in view


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_a_transfer_moves_only_the_record_its_client_opened(desk: Any, kind: str) -> None:
    """`expected_sig` of an item: a record of the same version with another signature is `version_conflict`."""
    studio = _studio(desk)
    admin, record_id = studio.scene.admin, str(uuid7())
    login = first_program._body() if kind == first_program.KIND else PROGRAM_LOGIN
    former, own = (studio.desk.record(admin, kind, record_id=record_id, body=login) for _ in range(2))
    assert _put(admin, own, 0).status_code == 200
    job, started = _start(studio, record_id)
    assert started.status_code == 200, started.text
    moved = _org_sealed(studio, kind, record_id)
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record_id}"

    def put(sig: str) -> Any:
        return admin.browser.put(url, json={"record": moved, "expected_version": 1, "expected_sig": sig})

    late = put(former["sig"])
    assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert put(own["sig"]).json() == {"state": "done", "version": 2}


def _org_sealed(studio: Studio, kind: str, record_id: str) -> Json:
    admin = studio.scene.admin
    if kind == KIND:
        return _sealed(studio, admin, record_id, 2)
    return first_program._org_record(studio, record_id, 2, admin)


def _full(answer: Any, program: str) -> None:
    """The refusal of one more further subscription, which names the program whose limit is reached."""
    expected = {"error": "size_exceeded", "detail": {"reason": f"{program}_program_full"}}
    assert (answer.status_code, answer.json()) == (400, expected), answer.text


def _small(monkeypatch: pytest.MonkeyPatch, most: int = 3) -> None:
    for name in ("agent_hub.credentials.records", "agent_hub.requests.store"):
        monkeypatch.setattr(f"{name}.MAX_SUBSCRIPTIONS", most)
    monkeypatch.setattr("agent_hub.subscriptions.orgowned.MAX_ITEMS", most)


def _first(studio: Studio) -> Any:
    """The answer to an admin's new subscription of the first program for the organization."""
    admin = studio.scene.admin
    record = first_program._org_record(studio, str(uuid7()), 1, admin)
    return first_program._put(admin, record, 0, org=studio.org)


def _second(studio: Studio) -> Any:
    """The answer to an admin's new further subscription of the second program."""
    admin = studio.scene.admin
    return _put(admin, _sealed(studio, admin, str(uuid7())), 0, org_id=studio.org)


def _fill(studio: Studio, kind: str, count: int) -> None:
    """`count` further records of the kind, written past the hub (placeholder bytes)."""
    now = studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        for _ in range(count):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'org', %s, false)",
                (uuid7(), studio.org, kind, b"x" * 28, b"s" * 64, now, now),
            )
    seen(studio.hub)


def _counts(studio: Studio) -> tuple[int, int]:
    """What the organization holds against the limit of the first and of the second program."""
    with studio.hub.pool.connection() as connection:
        first = records.held_subscriptions(connection, UUID(studio.org), first_program.KIND)
        return first, records.held_subscriptions(connection, UUID(studio.org), KIND)


@pytest.mark.parametrize("full", ["first", "second"])
def test_each_program_has_200_further_subscriptions_of_its_own(desk: Any, full: str) -> None:
    """The owner decision of 2026-12-24 (ADR-1882): 200 further subscriptions of one program leave the other's 200
    untouched - its next one is stored -, and the 201st of the same program is refused with that program's reason. A
    primary record counts like every other one (owner order of 2026-12-27)."""
    assert records.MAX_SUBSCRIPTIONS == 200
    studio = _studio(desk)
    _primary(studio)
    adds = {"first": _first, "second": _second}
    kinds = {"first": first_program.KIND, "second": KIND}
    other = "second" if full == "first" else "first"
    held = dict(zip(("first", "second"), _counts(studio), strict=True))
    assert held == {"first": 0, "second": 1}
    _fill(studio, kinds[full], 199 - held[full])
    assert adds[full](studio).status_code == 200  # the 200th
    _full(adds[full](studio), full)
    assert adds[other](studio).status_code == 200
    assert _counts(studio) == ((200, 2) if full == "first" else (1, 200))
    _fill(studio, kinds[other], 199 - held[other])
    assert _counts(studio) == (200, 200)
    _full(adds[other](studio), other)
    _full(adds[full](studio), full)


def test_a_full_second_program_refuses_every_way_to_a_new_one(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit of the second program (3 here) for an admin's client, a login request and a login asked before it was
    reached; a stored one is still written, and a place that came free is used again."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin = studio.scene.admin
    primary = _primary(studio)
    _created(studio)
    open_login = str(uuid7())
    request_id = _login(studio, open_login)
    _created(studio)
    assert _counts(studio) == (0, 3)
    _full(_second(studio), "second")
    _full(_ask(studio, admin, str(uuid7()))[1], "second")
    late = _write(studio, _sealed(studio, studio.scene.device, open_login), 0, request_id=request_id)
    _full(late, "second")
    assert _put(admin, _sealed(studio, admin, primary, 2), 1).status_code == 200
    further = [record_id for record_id, is_primary, _version in _held(studio) if not is_primary]
    assert admin.browser.delete(f"/v1/subscriptions/{further[0]}").status_code == 200
    assert _created(studio)


def test_a_full_first_program_leaves_the_logins_of_the_second_alone(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit of the first program (3 here) refuses its own next one and no login of a new subscription of the
    second program."""
    _small(monkeypatch)
    studio = _studio(desk)
    for _ in range(3):
        first_program._created(studio)
    _full(_first(studio), "first")
    slot = str(uuid7())
    request_id = _login(studio, slot)
    stored = _write(studio, _sealed(studio, studio.scene.device, slot), 0, request_id=request_id)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    assert _counts(studio) == (3, 1)


def _mine(studio: Studio) -> str:
    """A further subscription of the first program the admin owns."""
    admin, record_id = studio.scene.admin, str(uuid7())
    record = studio.desk.record(admin, first_program.KIND, record_id=record_id, body=first_program._body())
    assert _put(admin, record, 0).status_code == 200
    return record_id


def _start(studio: Studio, record_id: str) -> tuple[str, Any]:
    job = str(uuid7())
    body = {"id": job, "direction": "to_org", "filter": "domain=example.com", "subscriptions": [record_id]}
    url = f"/v1/orgs/{studio.org}/subscription-transfers"
    return job, studio.scene.admin.browser.post(url, json=body)


def _moved(studio: Studio, job: str, record_id: str) -> Any:
    admin = studio.scene.admin
    record = first_program._org_record(studio, record_id, 2, admin)
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record_id}"
    return admin.browser.put(url, json={"record": record, "expected_version": 1})


def test_a_transfer_counts_the_program_it_moves_alone(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A transfer to the organization moves subscriptions of the first program: a full second program refuses neither
    its start nor its item; the organization's own ones of the first program and the pending items towards it are the
    bound, for the start and for the item. A pending item of the second program takes no place of the first one's."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin = studio.scene.admin
    for _ in range(3):
        _created(studio)
    mine = [_mine(studio) for _ in range(3)]
    job, started = _start(studio, mine[0])
    assert started.status_code == 200, started.text
    # a pending item of the second program, marked with it as every start marks its items
    studio.execute(
        "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
        " updated_at, further, further_kind) VALUES (%s, %s, %s, %s, 'pending', now(), true, %s)",
        job, str(uuid7()), admin.id, studio.org, KIND,
    )  # fmt: skip
    first_program._created(studio)
    second_job, started = _start(studio, mine[1])  # one held, one pending, one more: the third place
    assert started.status_code == 200, started.text
    _full(_start(studio, mine[2])[1], "first")
    assert _moved(studio, job, mine[0]).status_code == 200
    first_program._created(studio)  # a client takes the place the pending item waits for
    assert _counts(studio) == (3, 3)
    _full(_moved(studio, second_job, mine[1]), "first")
    # the second program's limit is its own as well while the first one's is full
    further = [record_id for record_id, _primary_mark, _version in _held(studio)]
    assert admin.browser.delete(f"/v1/subscriptions/{further[0]}").status_code == 200
    assert _created(studio)
    _full(_second(studio), "second")


def _creating(studio: Studio, kind: str) -> Callable[[Any], Any]:
    """The store of a new further subscription of the kind by the admin, for a transaction of the test."""
    admin, record_id = studio.scene.admin, str(uuid7())
    first = kind == first_program.KIND
    record = first_program._org_record(studio, record_id, 1, admin) if first else _sealed(studio, admin, record_id)
    with studio.hub.pool.connection() as connection:
        key = records.identity_key(connection, UUID(admin.id))
    assert key is not None

    def create(connection: Any) -> Any:
        return records.put_identity(
            connection,
            owner=records.Owner(UUID(studio.org), records.ORG),
            record_id=UUID(record_id),
            record=record,
            expected_version=0,
            author=records.Author(id=UUID(admin.id), kind="user", sig_public=key),
            now=studio.hub.clock(),
            root_key=studio.hub.config.platform_root_key,
            kind=kind,
            org_subscriptions=True,
            given=Given(address=(1, SEALED)),
        )

    return create


def _full_error(error: Any, program: str) -> None:
    assert isinstance(error, HubError), error
    assert (error.code, error.detail) == ("size_exceeded", {"reason": f"{program}_program_full"})


@pytest.mark.parametrize("program", ["first", "second"])
def test_two_creations_at_once_never_pass_the_limit(desk: Any, monkeypatch: pytest.MonkeyPatch, program: str) -> None:
    """The other program is full and one place of this one is left: the second creation waits for the organization's
    lock (`records.lock_owner`), counts the first one's record and is refused; both programs end exactly full."""
    _small(monkeypatch)
    studio = _studio(desk)
    kind, other = (first_program.KIND, KIND) if program == "first" else (KIND, first_program.KIND)
    _fill(studio, other, 3)
    _fill(studio, kind, 2)
    result = _concurrent(studio, _creating(studio, kind), _creating(studio, kind), waits_on=OWNER_RELATIONS)
    _full_error(result, program)
    assert _counts(studio) == (3, 3)


def test_two_transfer_starts_at_once_never_pass_the_limit(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second program is full and one place of the first one is left: a transfer's start reserves it, and a second
    start waits for the same lock and finds none left."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin = studio.scene.admin
    mine = [_mine(studio) for _ in range(2)]
    _fill(studio, KIND, 3)
    _fill(studio, first_program.KIND, 2)
    first, second = (_starting(studio, admin, UUID(uuid7()), item, "domain=example.com") for item in mine)
    _full_error(_concurrent(studio, first, second, waits_on=OWNER_RELATIONS), "first")
    pending = "SELECT count(*) FROM hub.subscription_transfer_item WHERE to_owner = %s AND state = 'pending'"
    assert studio.rows(pending, studio.org) == [(1,)]
    assert _counts(studio) == (2, 3)


@pytest.mark.parametrize("ahead", ["creation", "start"])
def test_a_creation_and_a_transfer_start_at_once_never_pass_the_limit(
    desk: Any, monkeypatch: pytest.MonkeyPatch, ahead: str
) -> None:
    """The second program is full and one place of the first one is left. A start behind a creation finds none left. A
    creation behind a start takes the place, since a creation counts the stored records alone; the pending item is then
    refused at its write, so the organization never holds more than its limit."""
    _small(monkeypatch)
    studio = _studio(desk)
    record_id, job = _mine(studio), str(uuid7())
    _fill(studio, KIND, 3)
    _fill(studio, first_program.KIND, 2)
    create = _creating(studio, first_program.KIND)
    start = _starting(studio, studio.scene.admin, UUID(job), record_id, "domain=example.com")
    if ahead == "creation":
        _full_error(_concurrent(studio, create, start, waits_on=OWNER_RELATIONS), "first")
        assert studio.rows("SELECT count(*) FROM hub.subscription_transfer WHERE id = %s", job) == [(0,)]
    else:
        assert isinstance(_concurrent(studio, start, create, waits_on=OWNER_RELATIONS), records.Change)
        _full(_moved(studio, job, record_id), "first")
    assert _counts(studio) == (3, 3)


@pytest.mark.parametrize("ahead", ["creation", "item"])
def test_a_creation_and_an_item_write_at_once_never_pass_the_limit(
    desk: Any, monkeypatch: pytest.MonkeyPatch, ahead: str
) -> None:
    """The second program is full and a pending item waits for the last place of the first one: whichever of the item's
    write and a creation comes second waits for the organization's lock and is refused, and a refused item leaves the
    record with its owner."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin, record_id = studio.scene.admin, _mine(studio)
    _fill(studio, KIND, 3)
    _fill(studio, first_program.KIND, 2)
    job, started = _start(studio, record_id)
    assert started.status_code == 200, started.text
    create = _creating(studio, first_program.KIND)
    move = _put_item(studio, admin, job, first_program._org_record(studio, record_id, 2, admin), 1)
    first, second = (create, move) if ahead == "creation" else (move, create)
    _full_error(_concurrent(studio, first, second, waits_on=OWNER_RELATIONS), "first")
    assert _counts(studio) == (3, 3)
    owner = admin.id if ahead == "creation" else studio.org
    assert studio.rows("SELECT owner_id::text FROM hub.credential WHERE id = %s", record_id) == [(owner,)]


def test_two_creations_at_once_beside_a_pending_item_never_pass_the_limit(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pending item waits for the last place of the first program: of two creations at once one takes it, the other
    is refused, and so are a further start and the item itself."""
    _small(monkeypatch)
    studio = _studio(desk)
    waiting, other = _mine(studio), _mine(studio)
    _fill(studio, KIND, 3)
    _fill(studio, first_program.KIND, 2)
    job, started = _start(studio, waiting)
    assert started.status_code == 200, started.text
    creations = [_creating(studio, first_program.KIND) for _ in range(2)]
    _full_error(_concurrent(studio, *creations, waits_on=OWNER_RELATIONS), "first")
    _full(_start(studio, other)[1], "first")
    _full(_moved(studio, job, waiting), "first")
    assert _counts(studio) == (3, 3)


# --- the move of a person's own login beside a held one (ADR-1882 amendment of 2026-12-25) ---------------------------


def _transfer(studio: Studio, person: Any, direction: str, *moved: str) -> tuple[str, Any]:
    """The start of a job of logins of the second program; its ID and the answer."""
    job = str(uuid7())
    body = {"id": job, "direction": direction, "filter": "program", "subscriptions": list(moved)}
    return job, person.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)


def _item(studio: Studio, person: Any, job: str, record: Json, expected: int, *, use: Json | None = None) -> Any:
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record['header']['id']}"
    body: Json = {"record": record, "expected_version": expected}
    return person.browser.put(url, json=body if use is None else {**body, "use": use})


def _to_org(studio: Studio, person: Any) -> str:
    """The person's own login of the second program moved to the organization; the record's ID."""
    record_id = _own(studio, person)
    job, started = _transfer(studio, person, "to_org", record_id)
    assert started.status_code == 200, started.text
    moved = _item(studio, person, job, _sealed(studio, person, record_id, 2), 1)
    assert moved.json() == {"state": "done", "version": 2}, moved.text
    return record_id


def _exists(answer: Any) -> None:
    expected = {"error": "conflict", "detail": {"reason": "exists"}}
    assert (answer.status_code, answer.json()) == (409, expected), answer.text


def _mark(studio: Studio, record_id: str) -> list[tuple[Any, ...]]:
    query = "SELECT owner_id::text, owner_kind, is_primary, version FROM hub.credential WHERE id = %s"
    return studio.rows(query, record_id)


def test_the_logins_of_several_admins_move_to_the_organization_and_back(desk: Any) -> None:
    """The first login becomes the organization's primary record, the next ones further records - each keeps its ID, is
    listed and read by the organization's devices -, and each one moves back to the person who moved it alone, where
    it is the person's primary record again, also the further one and also the primary one beside a further one."""
    studio = _studio(desk)
    admin, other = studio.scene.admin, studio.promote(studio.scene.writer)
    for device in (studio.scene.device, studio.scene.other_device):
        _announce(studio, device, OWN_WORDS)
    first, second = _to_org(studio, admin), _to_org(studio, other)
    assert _held(studio) == [(first, True, 2), (second, False, 2)]
    assert [(row["id"], row["primary"]) for row in _list(studio)["program_records"]] == [(first, True), (second, False)]
    read = desk.client(studio.scene.device).get(f"/v1/device/subscriptions/{second}")
    assert (read.status_code, read.json()["record"]["header"]["version"]) == (200, 2)
    # nobody takes back what somebody else moved there
    for person, record_id in ((admin, second), (other, first)):
        _refused(_transfer(studio, person, "to_user", record_id)[1], 400, "request_invalid", "/subscriptions")
    for person, record_id in ((other, second), (admin, first)):
        job, started = _transfer(studio, person, "to_user", record_id)
        assert started.status_code == 200, started.text
        back = desk.record(person, KIND, record_id=record_id, version=3, body=PROGRAM_LOGIN)
        nobody = {"pool": False, "orgs": []}
        assert _item(studio, person, job, back, 2, use=nobody).json() == {"state": "done", "version": 3}
        assert _mark(studio, record_id) == [(person.id, "user", True, 3)]
        assert person.browser.get(f"/v1/me/credentials/{KIND}").json()["record"] == back
    assert _held(studio) == []


def test_a_person_takes_several_logins_back_beside_an_own_one(desk: Any) -> None:
    """A person holds several logins of the program like those of the first one (owner order of 2026-12-27): one job
    takes two back, each a further record beside the login the person stored after the start; whom each serves is what
    the client names, and one that names nothing serves the owner's own list alone (no use mirror)."""
    studio = _studio(desk)
    admin = studio.scene.admin
    first, second = _to_org(studio, admin), _to_org(studio, admin)
    mirrored = "SELECT credential_id::text, owner_id::text, pool, orgs FROM hub.subscription_use ORDER BY 1"
    assert studio.rows(mirrored) == sorted((item, studio.org, False, [studio.org]) for item in (first, second))
    job, started = _transfer(studio, admin, "to_user", first, second)
    assert started.status_code == 200, started.text
    own = _own(studio, admin)
    for record_id, use in ((first, None), (second, {"pool": False, "orgs": [studio.org]})):
        body = PROGRAM_LOGIN if use is None else {**PROGRAM_LOGIN, "use": use}
        back = desk.record(admin, KIND, record_id=record_id, version=3, body=body)
        assert _item(studio, admin, job, back, 2, use=use).json() == {"state": "done", "version": 3}
        assert _mark(studio, record_id) == [(admin.id, "user", False, 3)]
        assert admin.browser.get(f"/v1/subscriptions/{record_id}").json()["record"] == back
    assert studio.rows(mirrored) == [(second, admin.id, False, [studio.org])]
    assert _mark(studio, own) == [(admin.id, "user", True, 1)]
    assert _held(studio) == []


def test_a_use_named_in_a_move_goes_with_the_record_alone(desk: Any) -> None:
    """The use of an item belongs to its record: an item ended without one names none (`request_invalid`)."""
    studio = _studio(desk)
    admin = studio.scene.admin
    own = _own(studio, admin)
    job, started = _transfer(studio, admin, "to_org", own)
    assert started.status_code == 200, started.text
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{own}"
    use = {"pool": False, "orgs": [studio.org]}
    refused = admin.browser.put(url, json={"failed": "record_unreadable", "use": use}, extensions=UNCHECKED)
    _refused(refused, 400, "request_invalid")
    assert _mark(studio, own) == [(admin.id, "user", True, 1)]


def test_the_switch_guards_the_further_record_of_a_move(desk: Any) -> None:
    """Off, a login moves only to an organization that holds none: the start is `409 conflict` (`exists`) as before,
    and so is the item when the organization logged one in after the start. The way back of a further record creates
    nothing at the organization and works."""
    studio = _studio(desk)
    admin, other = studio.scene.admin, studio.promote(studio.scene.writer)
    own = _own(studio, admin)
    job, started = _transfer(studio, admin, "to_org", own)
    assert started.status_code == 200, started.text
    primary = _primary(studio)
    # an open login request of the organization holds every way back (`in_use`), whatever the switch says
    assert _expire(studio, admin) == 1
    further = _to_org(studio, other)
    with _without(desk, ORG_PROGRAM_SUBSCRIPTIONS):
        _exists(_item(studio, admin, job, _sealed(studio, admin, own, 2), 1))
        _exists(_transfer(studio, admin, "to_org", own)[1])
        assert _mark(studio, own) == [(admin.id, "user", True, 1)]
        back, started = _transfer(studio, other, "to_user", further)
        assert started.status_code == 200, started.text
        returned = desk.record(other, KIND, record_id=further, version=3, body=PROGRAM_LOGIN)
        done = {"state": "done", "version": 3, "own_sessions": False}  # the item names no use
        assert _item(studio, other, back, returned, 2).json() == done
    assert _held(studio) == [(primary, True, 1)]
    # on again, the pending item goes on: the organization logged in meanwhile, so the login becomes a further record
    assert _item(studio, admin, job, _sealed(studio, admin, own, 2), 1).json() == {"state": "done", "version": 2}
    assert _held(studio) == [(primary, True, 1), (own, False, 2)]


def test_a_moved_login_counts_against_the_limit_of_its_program(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit (3 here) holds for every login of the program, the one that becomes the primary record included: a
    pending further one takes a place, a start beyond it and an item whose place was taken meanwhile are refused with
    the program's reason, and a full first program refuses none."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin, other = studio.scene.admin, studio.promote(studio.scene.writer)
    _fill(studio, first_program.KIND, 3)
    _fill(studio, KIND, 2)
    primary = _to_org(studio, admin)
    assert _held(studio)[0] == (primary, True, 2)
    mine, theirs = _own(studio, admin), _own(studio, other)
    _full(_transfer(studio, admin, "to_org", mine)[1], "second")
    further = [record_id for record_id, is_primary, _version in _held(studio) if not is_primary]
    assert admin.browser.delete(f"/v1/subscriptions/{further[0]}").status_code == 200
    job, started = _transfer(studio, admin, "to_org", mine)
    assert started.status_code == 200, started.text
    marked = "SELECT further, further_kind FROM hub.subscription_transfer_item WHERE transfer_id = %s"
    assert studio.rows(marked, job) == [(True, KIND)]
    _full(_transfer(studio, other, "to_org", theirs)[1], "second")
    _created(studio)  # a client takes the place the pending item waits for
    _full(_item(studio, admin, job, _sealed(studio, admin, mine, 2), 1), "second")
    assert _mark(studio, mine) == [(admin.id, "user", True, 1)]
    assert _counts(studio) == (3, 3)


@pytest.mark.parametrize("program", ["first", "second"])
def test_two_jobs_never_reserve_the_last_place_together(
    desk: Any, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    """Review 2 of #3378: one place of the limit (3 here) is left and the organization holds no primary record. The
    first job reserves it, of the second program for the login that becomes the primary record; the second job is
    refused at its start, so an accepted one always finishes."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin, other = studio.scene.admin, studio.promote(studio.scene.writer)
    first = program == "first"
    kind = first_program.KIND if first else KIND
    _fill(studio, kind, 2)
    if first:
        mine = _mine(studio)
        job, started = _start(studio, mine)
        late = _start(studio, _mine(studio))[1]
    else:
        mine = _own(studio, admin)
        job, started = _transfer(studio, admin, "to_org", mine)
        late = _transfer(studio, other, "to_org", _own(studio, other))[1]
    assert started.status_code == 200, started.text
    _full(late, program)
    marked = "SELECT further, further_kind FROM hub.subscription_transfer_item WHERE transfer_id = %s"
    assert studio.rows(marked, job) == [(True, kind)]
    moved = _moved(studio, job, mine) if first else _item(studio, admin, job, _sealed(studio, admin, mine, 2), 1)
    assert moved.json() == {"state": "done", "version": 2}, moved.text
    assert _mark(studio, mine) == [(studio.org, "org", not first, 2)]
    assert _counts(studio) == ((3, 0) if first else (0, 3))


def test_a_pending_login_becomes_primary_when_the_primary_record_is_gone(desk: Any) -> None:
    """What the login becomes is judged at the item's write: the organization's primary record removed after the start
    leaves its place to the moved one."""
    studio = _studio(desk)
    admin = studio.scene.admin
    primary, own = _primary(studio), _own(studio, admin)
    job, started = _transfer(studio, admin, "to_org", own)
    assert started.status_code == 200, started.text
    assert admin.browser.delete(f"/v1/subscriptions/{primary}").status_code == 200
    assert _item(studio, admin, job, _sealed(studio, admin, own, 2), 1).json() == {"state": "done", "version": 2}
    assert _held(studio) == [(own, True, 2)]


# --- the list ------------------------------------------------------------------------------------------------------


def _limit(studio: Studio, key: str, kind: str, *, minutes: int, until: timedelta | None = None) -> str:
    """A limit the hub keeps under `key`, made `minutes` ago; its ID."""
    now, limit_id = studio.hub.clock(), str(uuid7())
    studio.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        limit_id, key, kind, now - timedelta(minutes=minutes), None if until is None else now + until, studio.org,
        str(uuid7()), studio.scene.device.id, now,
    )  # fmt: skip
    return limit_id


def _reading(studio: Studio, record_id: str, used: float) -> None:
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, false, %s, %s)",
        record_id,
        studio.org,
        Jsonb([window("five_hour", used, format_time(now + timedelta(hours=2)))]),
        now - timedelta(minutes=5),
        studio.scene.device.id,
    )


def test_the_list_names_every_record_with_its_reading_state_need_and_address(desk: Any) -> None:
    """`program_records`: the primary record first - the one a client from before reads -, then the further one, each
    with the sealed record and the row of a first-program subscription; `records=sealed` names the address of both."""
    studio = _studio(desk)
    first = first_program._created(studio)
    further, primary = _created(studio), _primary(studio)
    studio.execute("UPDATE hub.credential SET updated_at = updated_at + interval '1 hour' WHERE id = %s", further)
    _reading(studio, primary, 40)
    _reading(studio, further, 100)
    found = _list(studio, query="?records=sealed")
    assert [(row["id"], row["provider"]) for row in found["subscriptions"]] == [(first, "claude")]
    rows = found["program_records"]
    assert [row["provider"] for row in rows] == ["openai", "openai"]
    assert [(row["id"], row["primary"], row["kind"]) for row in rows] == [(primary, True, KIND), (further, False, KIND)]
    assert [row["record"]["header"]["id"] for row in rows] == [primary, further]
    assert [row["owner_id"] for row in rows] == [studio.org] * 2
    assert [row["reading"]["windows"][0]["used_percent"] for row in rows] == [40, 100]
    assert [row["state"]["usable"] for row in rows] == [True, False]
    assert [row["need"] for row in rows] == [None, None]
    assert {item["id"]: item["kind"] for item in found["addresses"]} == {
        first: first_program.KIND,
        primary: KIND,
        further: KIND,
    }
    # a refusal of the provider is kept under the record's ID, a mark of the primary's reading under the family's key
    _limit(studio, primary, limits.BLOCKED, minutes=3)
    _limit(studio, limits.own_key(studio.org, "openai"), limits.EXHAUSTED, minutes=2, until=timedelta(hours=1))
    [shown, other] = _list(studio)["program_records"]
    assert shown["need"]["cause"] == "provider_refused"
    assert shown["state"]["usable"] is False
    assert other["need"] is None
    # the two limits are the primary record's history, newest first, page by page
    path = f"/v1/subscriptions/{primary}/limits"
    history = studio.scene.admin.browser.get(path).json()
    assert [item["kind"] for item in history["limits"]] == ["exhausted", "blocked"]
    assert studio.scene.admin.browser.get(f"/v1/subscriptions/{further}/limits").json()["limits"] == []


def test_the_kas_login_comes_after_every_record_and_never_to_a_session(desk: Any) -> None:
    """The organization's KAS login (ADR-418 as amended on 2026-12-23) is the last item, with its kind and sealed record
    alone; an admin's agent paired to a session gets the subscriptions without it."""
    studio = _studio(desk)
    session = kas._in_session(studio, admin_agent(desk).actor)
    held = [_primary(studio), _created(studio)]
    login = kas._stored(studio)
    rows = _list(studio)["program_records"]
    assert [(row["kind"], row["record"]["header"]["id"]) for row in rows] == [
        *((KIND, record_id) for record_id in held),
        (kas.KAS, login),
    ]
    assert set(rows[-1]) == {"kind", "record"}
    assert [row["id"] for row in _list(studio, session)["program_records"]] == held


def test_the_records_of_the_second_program_are_paged_chosen_and_ordered(desk: Any) -> None:
    """The pages of `program_records` follow the rules of those of `subscriptions` (`test_org_owned.py`): the order of
    the whole list, the exact number, `need`, `state` and `sort`; each list counts its own program, and the requests
    beside a cut answer name both. The KAS login is the last item, and no choice names it."""
    studio = _studio(desk)
    first = first_program._created(studio)
    primary, *further = _primary(studio), _created(studio), _created(studio), _created(studio)
    login = kas._stored(studio)
    newest, waiting, handled = further
    for hours, record_id in enumerate((newest, waiting, handled, primary)):
        changed = studio.hub.clock() - timedelta(hours=hours)
        studio.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", changed, record_id)
    _need(studio, waiting, "manual")
    _need(studio, handled, None)
    _need(studio, first, "manual")
    _reading(studio, primary, 40)
    reader, path = studio.scene.admin.browser, f"/v1/orgs/{studio.org}/subscriptions"
    whole = _list(studio)
    listed = whole["program_records"]
    assert [row["record"]["header"]["id"] for row in listed] == [primary, newest, waiting, handled, login]

    def chosen(limit: int, **asked: str) -> list[str]:
        rows, totals = walk(reader, path, "program_records", limit=limit, part="program_records", **asked)
        assert totals == {len(rows)}
        return [str(row["record"]["header"]["id"]) for row in rows]

    for limit in (1, 2, 5):
        assert walk(reader, path, "program_records", limit=limit, part="program_records") == (listed, {5})
        assert chosen(limit, sort="attention") == [waiting, handled, newest, primary, login]
        assert chosen(limit, need="1") == [waiting, handled]
        assert (chosen(limit, state="usable"), chosen(limit, state="exhausted")) == ([primary], [])
    cut = _list(studio, query="?limit=1")
    assert (cut["subscriptions"], cut["subscriptions_total"]) == (whole["subscriptions"], 1)
    assert (cut["program_records"], cut["program_records_total"]) == (listed[:1], 5)
    assert (cut["owner_requests"]["count"], len(cut["owner_requests"]["subscriptions"])) == (2, 1)
    assert set(whole["owner_requests"]["subscriptions"]) == {first, waiting}
    # each row carries its sealed record already; the page names the addresses of its rows alone
    page = _list(studio, query="?part=program_records&limit=2&records=sealed")
    assert (page["records"], [item["id"] for item in page["addresses"]]) == ([], sorted((primary, newest)))


def test_the_history_of_the_primary_record_pages_over_both_keys(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refusals, "PAGE", 2)
    studio = _studio(desk)
    primary = _primary(studio)
    family = limits.own_key(studio.org, "openai")
    made = [
        _limit(studio, primary if minutes % 2 else family, limits.EXHAUSTED, minutes=minutes, until=timedelta(hours=1))
        for minutes in range(1, 6)
    ]
    seen: list[str] = []
    cursor: str | None = None
    for size in (2, 2, 1):
        params = {} if cursor is None else {"cursor": cursor}
        page = studio.scene.admin.browser.get(f"/v1/subscriptions/{primary}/limits", params=params).json()
        assert len(page["limits"]) == size
        seen += [item["id"] for item in page["limits"]]
        cursor = page["next_cursor"]
    assert (seen, cursor) == (made, None)


def test_the_rotation_takes_every_record_of_the_second_program(desk: Any) -> None:
    """All or nothing over the further records as well: a rotation without one is `409 version_conflict`."""
    studio = _studio(desk)
    scene = studio.scene
    held = [_primary(studio), _created(studio)]
    sealed = [
        studio.desk.record(
            studio.org_actor, KIND, record_id=record_id, version=2, epoch=2, author=scene.admin, key=studio.org_key(2),
            body=PROGRAM_LOGIN,
        )
        for record_id in held
    ]  # fmt: skip
    readers = [scene.device, scene.other_device, scene.admin]
    _refused(_key_epoch(studio, 2, readers, sealed[:1]), 409, "version_conflict")
    assert _key_epoch(studio, 2, readers, sealed).json() == {"epoch": 2, "records": 2}
    assert {row[2] for row in _held(studio)} == {2}


# --- the devices ---------------------------------------------------------------------------------------------------


def test_a_login_stores_the_record_it_names_and_no_other(desk: Any) -> None:
    """`program.login` with the ID of a new record: the device stores exactly that record, a repeat of the write is
    answered with its version, the request is bound to it, and neither another ID, the primary record nor a second
    creation after its removal is written by the same request."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    record_id, primary = str(uuid7()), _primary(studio)
    _id, answer = _ask(studio, admin, record_id, name="Seat 2", note="for reviews")
    assert answer.status_code == 200, answer.text
    # another device answers nothing of it
    sealed = _sealed(studio, device, record_id)
    other = studio.scene.other_device
    _refused(_write(studio, _sealed(studio, other, record_id), 0, other, request_id=_id), 403, "forbidden")
    assert _write(studio, sealed, 0, request_id=_id).json() == {"version": 1}
    assert _write(studio, sealed, 0, request_id=_id).json() == {"version": 1}
    bound = studio.rows("SELECT credential_id::text FROM hub.request_binding WHERE request_id = %s", _id)
    assert bound == [(record_id,)]
    assert _held(studio) == sorted([(primary, True, 1), (record_id, False, 1)], key=lambda row: not row[1])
    _refused(_write(studio, _sealed(studio, device, str(uuid7())), 0, request_id=_id), 403, "forbidden")
    _refused(_write(studio, _sealed(studio, device, primary, 2), 1, request_id=_id), 403, "forbidden")
    through = _store(studio, _sealed(studio, device, primary, 2), 1, request_id=_id)
    _refused(through, 400, "request_invalid", "/record/header/id")
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    _refused(_write(studio, sealed, 0, request_id=_id), 403, "forbidden")
    assert _held(studio) == [(primary, True, 1)]


def test_a_login_never_brings_back_a_removed_record(desk: Any) -> None:
    """A further record an admin removed: the login of it that was open at the removal stores nothing, and no new login
    names its ID, while the switch is on; a login of an ID nobody used still creates its record."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    record_id = _created(studio)
    request_id = _login(studio, record_id)
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    for version in (1, 2):
        answer = _write(studio, _sealed(studio, device, record_id, version), version - 1, request_id=request_id)
        _refused(answer, 403, "forbidden")
    _refused(_ask(studio, admin, record_id)[1], 400, "request_invalid", "/slot")
    assert _held(studio) == []
    other = str(uuid7())
    assert _write(studio, _sealed(studio, device, other), 0, request_id=_login(studio, other)).status_code == 200
    assert _held(studio) == [(other, False, 1)]


def test_a_login_bound_to_another_record_writes_nothing(desk: Any) -> None:
    """A binding the request's row or `hub.request_binding` holds already wins over the slot (`bind_record`)."""
    studio = _studio(desk)
    stored = _created(studio)
    request_id = _login(studio, stored)
    studio.execute(
        "INSERT INTO hub.request_binding (request_id, credential_id) VALUES (%s, %s)", request_id, str(uuid7())
    )
    refused = _write(studio, _sealed(studio, studio.scene.device, stored, 2), 1, request_id=request_id)
    _refused(refused, 400, "request_invalid", "/record/header/id")
    assert _held(studio) == [(stored, False, 1)]


def test_a_login_names_a_subscription_of_its_owner(desk: Any) -> None:
    """The slot of a `program.login`: a stored record of the organization, also its primary one, whose login is
    written through the route of before, or a new one, for a person as for an organization; no record of the first
    program or of somebody else. Logins of two records run side by side, a second one of the same record replaces the
    first."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    primary, further, own = _primary(studio), _created(studio), _own(studio, admin)
    first = first_program._created(studio)
    for slot in (first, own):
        _refused(_ask(studio, admin, slot)[1], 400, "request_invalid", "/slot")
    for slot in (further, primary):
        _refused(_ask(studio, admin, slot, org=False)[1], 400, "request_invalid", "/slot")
    assert _ask(studio, admin, own, org=False)[1].status_code == 200
    one, two = _login(studio, primary), _login(studio, further)
    assert [desk.state(item) for item in (one, two)] == ["pending", "pending"]
    again = _login(studio, further)
    assert [desk.state(item) for item in (one, two, again)] == ["pending", "failed", "pending"]
    assert _store(studio, _sealed(studio, device, primary, 2), 1, request_id=one).json() == {"version": 2}
    assert _write(studio, _sealed(studio, device, further, 2), 1, request_id=again).json() == {"version": 2}


@each_kind()
def test_a_login_of_a_primary_record_writes_that_record_alone(desk: Any, subscription_kind: str) -> None:
    """A login on a device writes one record, for both kinds: the one its request names (`slot`), else the one its first
    write named (`bind_record`). A record stored in its place meanwhile is never overwritten by that login."""
    kind, studio = subscription_kind, _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _announce(studio, device)
    client, path = desk.client(device), f"/v1/me/credentials/{kind}"

    def stored() -> str:
        record = desk.record(admin, kind, body=body_of(kind))
        answer = admin.browser.put(path, json={"record": record, "expected_version": 0})
        assert answer.status_code == 200, answer.text
        return str(record["header"]["id"])

    def login(slot: str | None) -> str:
        first = kind == first_program.KIND
        body = {"mode": "automatic"} if first else LOGIN_BODY
        envelope = desk.request(admin, device, "claude.login" if first else "program.login", body=body)
        sent = {"envelope": envelope, **({} if slot is None else {"slot": slot})}
        answer = admin.browser.post("/v1/device-requests", json=sent)
        assert answer.status_code == 200, answer.text
        return str(envelope["header"]["id"])

    def write(record_id: str, version: int, request_id: str) -> Any:
        record = desk.record(admin, kind, author=device, record_id=record_id, version=version, body=body_of(kind))
        body = {
            "record": record,
            "expected_version": version - 1,
            "request_id": request_id,
            "address": own_address(),
        }
        return client.put(f"/v1/device/credentials/{admin.id}/{kind}", json=body)

    for named in (True, False):
        own = stored()
        request_id = login(own if named else None)
        if not named:
            assert write(own, 2, request_id).json() == {"version": 2}  # the request is bound to it now
        assert admin.browser.delete(path).status_code == 200
        other = stored()
        _refused(write(other, 2, request_id), 400, "request_invalid", "/record/header/id")
        assert _mark(studio, other) == [(admin.id, "user", True, 1)]
        assert admin.browser.delete(path).status_code == 200


def test_a_step_of_a_login_needs_no_subscription(desk: Any) -> None:
    """A follow-up keeps the subscription of its root: its own `slot` is not read, as for the first program."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    root = _login(studio, str(uuid7()))
    envelope = desk.request(admin, device, "program.login", follows=root, body={**LOGIN_BODY, "owner": studio.org})
    sent = {"envelope": envelope, "org_id": studio.org, "slot": str(uuid7())}
    answer = admin.browser.post("/v1/device-requests", json=sent)
    assert answer.status_code == 200, answer.text
    assert studio.rows("SELECT slot FROM hub.device_request WHERE id = %s", envelope["header"]["id"]) == [(None,)]


def test_an_older_runner_gets_no_login_of_a_named_subscription(desk: Any) -> None:
    """A device that has not announced `model.program_records` would write the login into the primary record: it is
    `409 peer_outdated` with that device; the login without a subscription goes to it as before."""
    studio = Studio(desk)
    _first_key(studio)
    device = studio.scene.device
    program_device(desk, device)
    refused = _ask(studio, studio.scene.admin, str(uuid7()))[1]
    _refused(refused, 409, "peer_outdated")
    assert refused.json()["detail"] == {"devices": [device.id]}
    assert _ask(studio, studio.scene.admin, None)[1].status_code == 200
    # the runner before `model.program_personal` keeps an organization's records by ID, and ends every login of a person
    # that names a record, also the primary one, `upstream_error`: it gets only the one without an ID
    _announce(studio, device, PROGRAM_RECORDS)
    own = _own(studio, studio.scene.admin)
    assert _ask(studio, studio.scene.admin, str(uuid7()))[1].status_code == 200
    for slot in (own, str(uuid7())):
        refused = _ask(studio, studio.scene.admin, slot, org=False)[1]
        _refused(refused, 409, "peer_outdated")
        assert refused.json()["detail"] == {"devices": [device.id]}
    assert _ask(studio, studio.scene.admin, None, org=False)[1].status_code == 200
    # the runner of today takes both
    _announce(studio, device)
    for slot in (own, str(uuid7())):
        assert _ask(studio, studio.scene.admin, slot, org=False)[1].status_code == 200


def _personal_write(studio: Studio, record: Json, expected: int, request_id: str | None) -> Any:
    """`PUT /v1/device/subscriptions/{id}` of the scene's device for the admin itself."""
    body = {"owner_id": studio.scene.admin.id, "record": record, "expected_version": expected}
    if request_id is not None:
        body["request_id"] = request_id
    client = studio.desk.client(studio.scene.device)
    return client.put(f"/v1/device/subscriptions/{record['header']['id']}", json=body)


def test_a_device_stores_a_persons_further_login_the_request_names(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person's `program.login` with the ID of a new record: the device stores it beside the primary one as a further
    one, exactly that record and once; after its removal no login brings it back, and one beyond the limit (3 here) is
    refused before anybody signs in."""
    _small(monkeypatch)
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    own, record_id = _own(studio, admin), str(uuid7())
    request_id, answer = _ask(studio, admin, record_id, org=False)
    assert answer.status_code == 200, answer.text

    def sealed(item: str, version: int = 1) -> Json:
        return dict(desk.record(admin, KIND, record_id=item, version=version, author=device, body=PROGRAM_LOGIN))

    _refused(_personal_write(studio, sealed(str(uuid7())), 0, request_id), 403, "forbidden")
    _refused(_personal_write(studio, sealed(record_id), 0, None), 403, "forbidden")
    stored = sealed(record_id)
    for _ in range(2):  # an idempotent repeat
        assert _personal_write(studio, stored, 0, request_id).json() == {"version": 1}
    assert _mark(studio, record_id) == [(admin.id, "user", False, 1)]
    assert _mark(studio, own) == [(admin.id, "user", True, 1)]
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    _refused(_personal_write(studio, sealed(record_id), 0, request_id), 403, "forbidden")
    _refused(_ask(studio, admin, record_id, org=False)[1], 400, "request_invalid", "/slot")
    for _ in range(2):
        new = desk.record(admin, KIND, record_id=str(uuid7()), body=PROGRAM_LOGIN)
        assert _put(admin, new, 0).status_code == 200
    _full(_ask(studio, admin, str(uuid7()), org=False)[1], "second")


def test_the_elected_device_renews_a_further_record_and_a_new_login_ends_its_address(desk: Any) -> None:
    """The rules of the first program's further subscriptions (`renewal.may_renew`): the device the hub elects renews
    the record without a request, another key holder does not, a device without the key never; the primary record is
    not written here."""
    studio = _studio(desk)
    device, other = studio.scene.device, studio.scene.other_device
    further, primary = _created(studio), _primary(studio)
    _online(studio, device)
    _refused(_write(studio, _sealed(studio, other, further, 2), 1, other), 403, "forbidden")
    stranger = desk.stranger_device()
    _refused(_write(studio, _sealed(studio, stranger, further, 2), 1, stranger), 403, "forbidden")
    assert _write(studio, _sealed(studio, device, further, 2), 1).json() == {"version": 2}
    _refused(_write(studio, _sealed(studio, device, primary, 2), 1), 403, "forbidden")
    # nobody renews what is not stored, and no device writes one for a person
    _refused(_write(studio, _sealed(studio, device, str(uuid7())), 0), 403, "forbidden")
    admin = studio.scene.admin
    mine = desk.record(admin, KIND, record_id=str(uuid7()), author=device, body=PROGRAM_LOGIN)
    body = {"owner_id": admin.id, "record": mine, "expected_version": 0}
    answer = desk.client(device).put(f"/v1/device/subscriptions/{mine['header']['id']}", json=body)
    _refused(answer, 403, "forbidden")


def test_a_device_reads_the_records_by_id_and_lists_them_by_kind(desk: Any) -> None:
    """Every holder of the organization's key reads each record by its ID; the list names one kind, the first
    program's without `kind` as before, and clears the notice of that kind alone."""
    studio = _studio(desk)
    other = desk.client(studio.scene.other_device)
    first, further = first_program._created(studio), _created(studio)
    primary = _primary(studio)
    noticed = "SELECT kind FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s ORDER BY kind"
    left = (noticed, studio.scene.other_device.id, studio.org)
    assert studio.rows(*left) == [(first_program.KIND,), (KIND,)]
    base = f"/v1/device/subscriptions?owner_id={studio.org}"
    assert [(row["id"], row["provider"]) for row in other.get(base).json()["subscriptions"]] == [(first, "claude")]
    assert studio.rows(*left) == [(KIND,)]
    listed = other.get(f"{base}&kind={KIND}").json()["subscriptions"]
    assert {row["id"]: row["primary"] for row in listed} == {primary: True, further: False}
    assert [row["provider"] for row in listed] == ["openai", "openai"]
    assert studio.rows(*left) == []
    for record_id in (primary, further):
        read = other.get(f"/v1/device/subscriptions/{record_id}")
        assert (read.status_code, read.json()["record"]["header"]["id"]) == (200, record_id)
        stranger = desk.client(desk.stranger_device())
        assert stranger.get(f"/v1/device/subscriptions/{record_id}").status_code == 404
    unknown = other.get(f"{base}&kind=openai_api_key", extensions=UNCHECKED)
    _refused(unknown, 400, "request_invalid")


def _first_login(studio: Studio) -> None:
    """A device's answer to an admin's login: a new subscription of the first program."""
    record_id, admin, device = str(uuid7()), studio.scene.admin, studio.scene.device
    body = {"mode": "automatic", "subscription_id": record_id}
    envelope = studio.desk.request(admin, device, "claude.login", body=body)
    sent = admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    answer = first_program._new_login(studio, record_id, envelope)
    written = studio.desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=answer)
    assert written.status_code == 200, written.text


def _further_login(studio: Studio) -> None:
    """The same of the second program, under the ID the request names."""
    record_id = str(uuid7())
    record = _sealed(studio, studio.scene.device, record_id)
    written = _write(studio, record, 0, request_id=_login(studio, record_id))
    assert written.status_code == 200, written.text


@pytest.mark.parametrize(
    ("write", "kind"),
    [
        (first_program._created, first_program.KIND),
        (_first_login, first_program.KIND),
        (_created, KIND),
        (_further_login, KIND),
        (_primary, KIND),
    ],
    ids=["first, by an admin", "first, by a login", "second, by an admin", "second, by a login", "second, primary"],
)
def test_every_login_of_an_organization_marks_the_members_whose_hosted_orchestrator_waits(
    desk: Any, monkeypatch: pytest.MonkeyPatch, write: Callable[[Studio], Any], kind: str
) -> None:
    """Every way an organization's subscription is stored, of either program, continues the hosted orchestrators of its
    members (`model_retry.after_org_credential`), also a login the platform made itself; a device's renewal of a stored
    one, a write that left the login alone and a logout mark nobody."""
    studio = _studio(desk)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    task, _session = studio.scene.start_session()
    studio.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable', agent_profile = %s"
        " WHERE id = %s",
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
        task,
    )
    marks = "SELECT owner_id::text, writes, ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due"
    write(studio)
    scheduler_signals.wait()
    written = [(studio.scene.writer.id, 0, [model_retry.ORG_KIND + kind])]  # `writes` counts those after the first
    assert studio.rows(marks) == written
    [(record_id, primary)] = studio.rows(
        "SELECT id::text, is_primary FROM hub.credential WHERE owner_id = %s", studio.org
    )
    admin, device = studio.scene.admin, studio.scene.device
    _online(studio, device)

    def sealed(author: Any, version: int) -> Json:
        if kind == KIND:
            return _sealed(studio, author, record_id, version)
        return first_program._org_record(studio, record_id, version, author)

    def by_device(version: int, **said: Any) -> Any:
        record = sealed(device, version)
        if primary:
            return _store(studio, record, version - 1, renewal=True, **said)
        return _write(studio, record, version - 1, **said)

    def after(answer: Any, version: int) -> list[tuple[Any, ...]]:
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        scheduler_signals.wait()
        return studio.rows(marks)

    assert after(by_device(2), 2) == written
    # a new name or note is no login either
    assert after(_put(admin, sealed(admin, 3), 2, same_login=True), 3) == written
    # a logout ends the login: an attempt would find no access
    assert after(_put(admin, sealed(admin, 4), 3, logout=True), 4) == written
    # the platform's own login names the account's address without a request
    named = {"address": own_address(studio.org_epoch()), "addresses": [org_address(studio.org)]}
    assert after(by_device(5, **named), 5) == [(studio.scene.writer.id, 1, [model_retry.ORG_KIND + kind])]


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_every_login_of_a_persons_further_subscription_marks_its_owner_while_a_task_waits(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Written by its ID, by the owner or by the platform's own login (`model_retry.after_own_record`); a new name
    or note, a device's renewal, a repeat of the stored bytes and a logout, which says so (`logout`), mark nobody."""
    studio = _studio(desk)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    writer, device, record_id = studio.scene.writer, studio.scene.device, str(uuid7())
    marks = "SELECT owner_id::text, writes, ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due"

    def sealed(author: Any, version: int) -> Json:
        body = {**body_of(kind), "token": f"t{version}", "refresh_token": f"r{version}"}
        return dict(desk.record(writer, kind, record_id=record_id, version=version, author=author, body=body))

    def by_device(version: int, **said: Any) -> Any:
        body = {"owner_id": writer.id, "record": sealed(device, version), "expected_version": version - 1, **said}
        return desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=body)

    def after(answer: Any, version: int) -> list[tuple[Any, ...]]:
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        scheduler_signals.wait()
        return studio.rows(marks)

    first = sealed(writer, 1)
    assert after(_put(writer, first, 0), 1) == []  # no task waits
    task, _session = studio.scene.start_session()
    studio.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable' WHERE id = %s", task
    )
    assert after(_put(writer, first, 0), 1) == []
    # `writes` counts those after the first
    assert after(_put(writer, sealed(writer, 2), 1, address=own_address()), 2) == [(writer.id, 0, [kind])]
    assert after(_put(writer, sealed(writer, 3), 2, same_login=True), 3) == [(writer.id, 0, [kind])]
    _online(studio, device)
    assert after(by_device(4), 4) == [(writer.id, 0, [kind])]
    assert after(by_device(5, address=own_address()), 5) == [(writer.id, 1, [kind])]
    # the tool names no address for the login of the computer it writes into a record; an older client's logout looks
    # the same, so only the word tells them apart
    assert after(_put(writer, sealed(writer, 6), 5), 6) == [(writer.id, 2, [kind])]
    assert after(_put(writer, sealed(writer, 7), 6, logout=True), 7) == [(writer.id, 2, [kind])]
    # an owner's client names the address of the account the record stays named for beside it
    assert after(_put(writer, sealed(writer, 8), 7, logout=True, address=own_address()), 8) == [(writer.id, 2, [kind])]


LOGIN_STATE = f"SELECT c.version, c.ended_version, {records.LOGGED_IN} FROM hub.credential c WHERE c.id = %s"
"""The version of a record, the one that ended its login, and whether it holds a login."""
LOGIN_TIME = f"SELECT {records.LOGIN_AT} FROM hub.credential c WHERE c.id = %s"


class LoginTimes:
    """The time of a record's login after each of its writes, which are a second apart (ADR-4686)."""

    def __init__(self, desk: Any, studio: Studio, record_id: str) -> None:
        self.desk, self.studio, self.record_id = desk, studio, record_id
        self.found: list[Any] = []

    def noted(self) -> None:
        self.found.extend(row[0] for row in self.studio.rows(LOGIN_TIME, self.record_id))
        self.desk.hub.clock.advance(1)

    def moved(self) -> list[bool]:
        """Per write after the first one: it moved the time, so it counts as a login."""
        return [now != before for before, now in pairwise(self.found)]


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
@pytest.mark.parametrize("owner", ["organization", "person"])
def test_a_further_record_stays_logged_out_until_a_login(desk: Any, owner: str, kind: str) -> None:
    """The version a logout by ID stored is kept (`hub.credential.ended_version`), also over a new name and the write of
    a device that made no login; a login of the owner's client or of the platform itself ends it. The time of the login
    moves with the same writes."""
    studio = _studio(desk)
    org, record_id, device = owner == "organization", str(uuid7()), studio.scene.device
    times = LoginTimes(desk, studio, record_id)
    author = studio.scene.admin if org else studio.scene.writer
    _online(studio, device)

    def sealed(version: int, by: Any) -> Json:
        if not org:
            body = {**body_of(kind), "token": f"t{version}", "refresh_token": f"r{version}"}
            return dict(desk.record(author, kind, record_id=record_id, version=version, author=by, body=body))
        if kind == KIND:
            return _sealed(studio, by, record_id, version)
        return first_program._org_record(studio, record_id, version, by)

    def after(answer: Any, version: int) -> tuple[Any, ...]:
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        [found] = studio.rows(LOGIN_STATE, record_id)
        times.noted()
        return tuple(found)

    def by_owner(version: int, **said: Any) -> tuple[Any, ...]:
        return after(_put(author, sealed(version, author), version - 1, **said), version)

    def by_device(version: int, **said: Any) -> tuple[Any, ...]:
        body = {"owner_id": studio.org if org else author.id, "record": sealed(version, device), **said}
        url = f"/v1/device/subscriptions/{record_id}"
        return after(desk.client(device).put(url, json={**body, "expected_version": version - 1}), version)

    assert by_owner(1, **({"org_id": studio.org} if org else {})) == (1, None, True)
    assert by_owner(2, logout=True) == (2, 2, False)
    assert by_owner(3, same_login=True) == (3, 3, False)
    assert by_device(4) == (4, 4, False)
    assert by_owner(5) == (5, None, True)
    assert by_device(6) == (6, None, True)
    assert by_owner(7, logout=True) == (7, 7, False)
    # the platform's own login names the account's address without a request
    named: Json = {"address": own_address(studio.org_epoch()), "addresses": [org_address(studio.org)]} if org else {}
    assert by_device(8, **(named or {"address": own_address()})) == (8, None, True)
    assert times.moved() == [True, False, False, True, False, True, True]


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_a_logged_out_record_stays_so_at_its_new_owner(desk: Any, kind: str) -> None:
    """A move writes the same login under another key (`orgowned.put_item`), so one that ended is none there either, and
    one that is there stays one, since the same time."""
    studio = _studio(desk)
    person, record_id = studio.promote(studio.scene.writer), str(uuid7())
    times = LoginTimes(desk, studio, record_id)
    login = PROGRAM_LOGIN if kind == KIND else first_program._body()

    def own(version: int) -> Json:
        return dict(desk.record(person, kind, record_id=record_id, version=version, body=login))

    def moved(direction: str, version: int) -> tuple[Any, ...]:
        if direction == "to_user":
            record = own(version)
        elif kind == KIND:
            record = _sealed(studio, person, record_id, version)
        else:
            record = first_program._org_record(studio, record_id, version, person)
        job, started = _transfer(studio, person, direction, record_id)
        assert started.status_code == 200, started.text
        answer = _item(studio, person, job, record, version - 1, use={"pool": False, "orgs": []})
        assert (answer.status_code, answer.json()["version"]) == (200, version), answer.text
        [found] = studio.rows(LOGIN_STATE, record_id)
        times.noted()
        return tuple(found)

    assert desk.put(person, own(1), 0).status_code == 200
    times.noted()
    assert moved("to_org", 2) == (2, None, True)
    assert moved("to_user", 3) == (3, None, True)
    ended = _put(person, own(4), 3, logout=True, use={"pool": False, "orgs": []})
    assert ended.status_code == 200, ended.text
    times.noted()
    assert moved("to_org", 5) == (5, 5, False)
    assert moved("to_user", 6) == (6, 6, False)
    assert times.moved() == [False, False, True, False, False]


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
@pytest.mark.parametrize("owner", ["organization", "person"])
def test_a_use_that_releases_a_subscription_further_marks_the_waiting_ones(
    desk: Any, monkeypatch: pytest.MonkeyPatch, owner: str, kind: str
) -> None:
    """Review 1 of #4174: a subscription that was measured only serves nobody, so its release continues what waits, also
    while its login stayed (`store.releases_further`). The same use again and a use that takes something away
    continue nothing while the login stayed."""
    studio = _studio(desk)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    org, record_id = owner == "organization", str(uuid7())
    author = studio.scene.admin if org else studio.scene.writer
    marks = "SELECT owner_id::text, writes FROM hub.model_retry_due"
    login = PROGRAM_LOGIN if kind == KIND else first_program._body()

    def sealed(version: int) -> Json:
        if not org:
            return dict(studio.desk.record(author, kind, record_id=record_id, version=version, body=login))
        if kind == KIND:
            return _sealed(studio, author, record_id, version)
        return first_program._org_record(studio, record_id, version, author)

    def used(version: int, orgs: list[str], *, pool: bool = False, **said: Any) -> list[tuple[Any, ...]]:
        answer = _put(author, sealed(version), version - 1, use={"pool": pool, "orgs": orgs}, **said)
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        scheduler_signals.wait()
        return studio.rows(marks)

    nobody: Json = {"pool": False, "orgs": []}
    created = _put(author, sealed(1), 0, use=nobody, **({"org_id": studio.org} if org else {}))
    assert created.status_code == 200, created.text
    task, _session = studio.scene.start_session()
    studio.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable' WHERE id = %s", task
    )
    if org:
        profile = Jsonb(BUILTIN[ORCHESTRATOR].as_json())
        studio.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", profile, task)
    waiting = studio.scene.writer.id
    assert used(2, [], same_login=True) == []
    assert used(3, [studio.org], same_login=True) == [(waiting, 0)]  # `writes` counts those after the first
    assert used(4, [studio.org], same_login=True) == [(waiting, 0)]
    assert used(5, [studio.org]) == [(waiting, 1)]  # says nothing of a login that stayed
    assert used(6, [], same_login=True) == [(waiting, 1)]
    # a record that holds no login any more serves nobody, whoever its use names
    assert used(7, [studio.org], logout=True) == [(waiting, 1)]
    assert used(8, [], same_login=True) == [(waiting, 1)]
    if org:
        return
    # the pool and the person's own sessions are releases as well
    assert used(9, [], pool=True, same_login=True) == [(waiting, 2)]
    assert used(10, [author.id], addresses=[], same_login=True) == [(waiting, 3)]


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_a_move_that_releases_a_subscription_newly_marks_the_waiting_ones(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Follow-up to #4174: a subscription moved to an organization serves it, and one that comes back as the login of
    the own sessions serves its person again, so what waits there continues (`store.serves` before and after the move,
    also where a trigger writes the use with it). A repeat of the stored item and a move after which it serves nobody
    continue nothing."""
    studio = _studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        _announce(studio, device, OWN_WORDS)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    person, record_id = studio.promote(studio.scene.writer), str(uuid7())
    login = PROGRAM_LOGIN if kind == KIND else first_program._body()
    primary = desk.record(person, kind, record_id=record_id, body=login)
    assert desk.put(person, primary, 0).status_code == 200
    task, _session = studio.scene.start_session()
    studio.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable', agent_profile = %s"
        " WHERE id = %s",
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
        task,
    )
    marks = "SELECT owner_id::text, writes, ARRAY(SELECT jsonb_object_keys(kinds) ORDER BY 1) FROM hub.model_retry_due"

    def moved(direction: str, version: int, use: Json | None) -> list[tuple[Any, ...]]:
        if direction == "to_user":
            record = desk.record(person, kind, record_id=record_id, version=version, body=login)
        elif kind == KIND:
            record = _sealed(studio, person, record_id, version)
        else:
            record = first_program._org_record(studio, record_id, version, person)
        job, started = _transfer(studio, person, direction, record_id)
        assert started.status_code == 200, started.text
        found: list[list[tuple[Any, ...]]] = []
        for _repeat in range(2):
            answer = _item(studio, person, job, record, version - 1, use=use)
            assert (answer.status_code, answer.json()["version"]) == (200, version), answer.text
            scheduler_signals.wait()
            found.append(studio.rows(marks))
        assert found[0] == found[1]
        return found[0]

    nobody: Json = {"pool": False, "orgs": []}
    of_org = model_retry.ORG_KIND + kind
    # a client that names no use: the trigger lets the second program's record serve the organization all the same
    first = moved("to_org", 2, None if kind == KIND else {"pool": False, "orgs": [studio.org]})
    assert first == [(person.id, 0, [of_org])]  # `writes` counts those after the first
    back = [(person.id, 1, sorted([kind, of_org]))]
    assert moved("to_user", 3, nobody) == back
    assert studio.rows("SELECT is_primary FROM hub.credential WHERE id = %s", record_id) == [(True,)]
    assert moved("to_org", 4, nobody) == back


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_the_use_of_a_primary_record_marks_its_owner_only_for_whom_it_did_not_serve(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The primary record serves its owner's sessions already, so a use that names the owner alone is no release."""
    studio = _studio(desk)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    writer, login = studio.scene.writer, PROGRAM_LOGIN if kind == KIND else first_program._body()
    primary = studio.desk.record(writer, kind, body=login)
    assert studio.desk.put(writer, primary, 0).status_code == 200
    task, _session = studio.scene.start_session()
    studio.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable' WHERE id = %s", task
    )
    for version, orgs, marked in ((2, [writer.id], []), (3, [writer.id, studio.org], [(writer.id, 0)])):
        own = str(primary["header"]["id"])
        record = studio.desk.record(writer, kind, record_id=own, version=version, body=login)
        use = {"pool": False, "orgs": orgs}
        named = [org_address(org) for org in orgs if org != writer.id]
        answer = _put(writer, record, version - 1, use=use, addresses=named, same_login=True)
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        scheduler_signals.wait()
        assert studio.rows("SELECT owner_id::text, writes FROM hub.model_retry_due") == marked


@pytest.mark.parametrize("kind", [first_program.KIND, KIND])
def test_a_login_of_a_person_on_a_device_marks_the_person_whose_task_waits(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The same for a person's own record a device stores by its ID, of either program (`model_retry.after_own_record`):
    the login marks its owner once, the repeat of the stored bytes and a renewal mark nobody."""
    studio = _studio(desk)
    monkeypatch.setattr(model_retry, "continue_later", lambda _context, _owner: 0)  # the mark stays as written
    task, _session = studio.scene.start_session()
    failed = "UPDATE hub.task SET state = 'failed', state_reason = 'model_access_unavailable' WHERE id = %s"
    studio.execute(failed, task)
    writer, device, record_id = studio.scene.writer, studio.scene.device, str(uuid7())
    marks = "SELECT owner_id::text, writes, ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due"

    def write(version: int, request_id: str | None) -> None:
        answer = persons._device_put(desk.client(device), writer, versions[version], version - 1, request_id)
        assert (answer.status_code, answer.json()) == (200, {"version": version}), answer.text
        scheduler_signals.wait()
        assert studio.rows(marks) == [(writer.id, 0, [kind])]  # `writes` counts those after the first

    versions = {
        version: desk.record(writer, kind, record_id=record_id, version=version, author=device) for version in (1, 2)
    }
    request = persons._login(desk, writer, device, kind, record_id)
    assert studio.rows(marks) == []
    write(1, request)
    write(1, request)
    _online(studio, device)
    write(2, None)
