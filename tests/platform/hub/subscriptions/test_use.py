"""U-HUB-subscriptions (ADR-090 section 3): the plaintext mirror of a further subscription's use, set with `PUT
/v1/subscriptions/{id}` `use`, and the subscriptions a device is told about in `GET /v1/device/state`
`subscriptions.shared` (by the one rule of the list, ADR-788: an organization it serves, or the operator's pool on a
platform device, and only owners whose `CK` it holds; each with the organizations it is released for). Below
them the use of a record that comes to an organization or goes back to a person."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL
from agent_hub.models import limits
from agent_hub.subscriptions import store
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_org_program_manage as second_program
from tests.platform.hub.subscriptions.outcome_support import seen

KIND, SECOND = "claude_subscription", "openai_subscription"
RESET: Json = {"resets_at": None, "severity": None}
both_programs = pytest.mark.parametrize("kind", [KIND, SECOND])


def _put(desk: Desk, owner: Actor, kind: str, *, version: int = 1, record_id: str | None = None, **use: Any) -> str:
    record = desk.record(owner, kind, record_id=record_id or uuid7(), version=version)
    body: Json = {"record": record, "expected_version": version - 1}
    if use:
        body["use"] = use
    response = owner.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text
    return str(record["header"]["id"])


def _shared(desk: Desk, device: Actor) -> list[Json]:
    return list(desk.client(device).get("/v1/device/state").json()["subscriptions"]["shared"])


def _mirror(desk: Desk, record_id: str) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT pool, orgs FROM hub.subscription_use WHERE credential_id = %s", record_id)


@both_programs
def test_the_use_mirror_is_set_kept_and_removed(desk: Desk, kind: str) -> None:
    writer, org = desk.scene.writer, desk.scene.org
    record_id = _put(desk, writer, kind, pool=False, orgs=[org, org])
    assert _mirror(desk, record_id) == [(False, [org])]
    _put(desk, writer, kind, version=2, record_id=record_id)  # without `use` the mirror stays
    assert _mirror(desk, record_id) == [(False, [org])]
    _put(desk, writer, kind, version=3, record_id=record_id, pool=False, orgs=[])
    assert _mirror(desk, record_id) == []
    _put(desk, writer, kind, version=4, record_id=record_id, pool=True, orgs=[])
    assert writer.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    assert _mirror(desk, record_id) == []


def _measured(desk: Desk, owner: Actor, kind: str, record_id: str) -> None:
    """The owner's primary record was read and is used up, as the hub keeps both for its program."""
    now, device = desk.hub.clock(), desk.scene.device.id
    until, windows = now + timedelta(hours=2), json.dumps([{"window": "five_hour", "used_percent": 100, **RESET}])
    if kind == KIND:
        desk.world.rows(
            'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at,'
            " device_id) VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s) RETURNING owner_id",
            *(owner.id, until, now, device),
        )
    else:
        desk.world.rows(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, %s::jsonb, false, %s, %s) RETURNING owner_id",
            *(record_id, owner.id, windows, now, device),
        )
    key = limits.own_key(owner.id, None if kind == KIND else "openai")
    for ends, ended in ((until, None), (now, None), (until, now)):  # one that holds, one that is over, one that ended
        desk.world.rows(
            "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
            " created_at) VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            *(uuid7(), key, now, ends, ended, desk.scene.org, uuid7(), device, now),
        )


def _row(owner: Actor, record_id: str) -> Json:
    listed = owner.browser.get("/v1/me/subscriptions?list=one").json()["subscriptions"]
    return next(dict(row) for row in listed if row["id"] == record_id)


@both_programs
def test_the_first_record_of_a_person_gets_its_use_like_every_other_one(desk: Desk, kind: str) -> None:
    """ADR-1882, amendment of 2026-12-28: a person's primary record takes a use as well. From then on it is one like any
    other: released where its use says, with the reading and the used-up quota it had, and nothing gets its mark."""
    writer, reader, device, org = desk.scene.writer, desk.scene.reader, desk.scene.device, desk.scene.org
    first = desk.record(writer, kind)
    record_id = str(first["header"]["id"])
    assert desk.put(writer, first, 0).status_code == 200
    _measured(desk, writer, kind, record_id)
    seen(desk.hub)
    before = _row(writer, record_id)
    assert (before["primary"], before["reading"]["unreadable"]) == (True, False)
    second = {"record": desk.record(writer, kind, record_id=record_id, version=2), "expected_version": 1}
    path = f"/v1/subscriptions/{record_id}"
    assert writer.browser.put(path, json=second).status_code == 403  # another change has its own route
    desk.client(device).get(f"/v1/device/subscriptions?owner_id={writer.id}&kind={kind}")  # clears the notice
    _put(desk, writer, kind, version=2, record_id=record_id, pool=False, orgs=[org])
    after = _row(writer, record_id)
    assert (after["primary"], after["reading"]) == (False, before["reading"])
    assert _mirror(desk, record_id) == [(False, [org])]
    marks = "SELECT kind, identity, ended_at FROM hub.access_limit WHERE access_key = %s"
    assert desk.world.rows(marks, record_id) == [("exhausted", None, None)]
    assert writer.id in desk.client(device).get("/v1/device/state").json()["credentials_changed"]
    # a member of the organization sees it; it is written by its ID alone from now on, without a use too
    assert [row["id"] for row in reader.browser.get("/v1/me/subscriptions").json()["shared"]] == [record_id]
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    _put(desk, writer, kind, version=3, record_id=record_id)
    assert _mirror(desk, record_id) == [(False, [org])]
    # a login without an ID makes a record of its own and touches this one no more
    other = desk.record(writer, kind)
    assert desk.put(writer, other, 0).status_code == 200
    assert _row(writer, record_id)["primary"] is False


@both_programs
def test_the_repeat_of_a_stored_write_ends_no_mark(desk: Desk, kind: str) -> None:
    """The stored bytes of a primary record, sent again by its ID with a use, seal no use: nothing changes. The repeat
    of the write that did end the mark is answered like any repeat."""
    writer, org = desk.scene.writer, desk.scene.org
    first = desk.record(writer, kind)
    record_id = str(first["header"]["id"])
    assert desk.put(writer, first, 0).status_code == 200
    path, stored = f"/v1/subscriptions/{record_id}", "SELECT version, is_primary FROM hub.credential WHERE id = %s"
    for more in ({}, {"expected_sig": "A" * 86}):
        body = {"record": first, "expected_version": 0, "use": {"pool": False, "orgs": []}, **more}
        refused = writer.browser.put(path, json=body)
        assert (refused.status_code, refused.json()) == (
            409,
            {"error": "version_conflict", "detail": {"expected": 1}},
        )
        assert desk.world.rows(stored, record_id) == [(1, True)]
    second = desk.record(writer, kind, record_id=record_id, version=2)
    body = {"record": second, "expected_version": 1, "use": {"pool": False, "orgs": [org]}}
    for _ in range(2):
        answer = writer.browser.put(path, json=body)
        assert (answer.status_code, answer.json()) == (200, {"version": 2})
        assert desk.world.rows(stored, record_id) == [(2, False)]
        assert _mirror(desk, record_id) == [(False, [org])]


@both_programs
def test_a_member_who_sees_the_owner_cannot_write_the_shared_record(desk: Desk, kind: str) -> None:
    """ADR-754: a member of the organization sees another member's released subscription with its owner, and a write of
    the member's own record under its ID is `409 id_conflict`: the record, its version and its use stay the owner's."""
    writer, reader, org = desk.scene.writer, desk.scene.reader, desk.scene.org
    released = _put(desk, writer, kind, pool=False, orgs=[org])
    seen(desk.hub)
    listed = reader.browser.get("/v1/me/subscriptions").json()["shared"]
    assert [(row["id"], row["owner_id"]) for row in listed] == [(released, writer.id)]
    before = desk.world.rows("SELECT owner_id::text, version FROM hub.credential WHERE id = %s", released)
    record = desk.record(reader, kind, record_id=released, version=2)
    body = {"record": record, "expected_version": 1, "use": {"pool": False, "orgs": []}}
    response = reader.browser.put(f"/v1/subscriptions/{released}", json=body)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})
    assert desk.world.rows("SELECT owner_id::text, version FROM hub.credential WHERE id = %s", released) == before
    assert _mirror(desk, released) == [(False, [org])]


@both_programs
def test_a_device_is_told_about_subscriptions_for_its_organizations(desk: Desk, kind: str) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    org = desk.scene.org
    assert _shared(desk, device) == []
    named = _put(desk, writer, kind, pool=False, orgs=[org])
    _put(desk, writer, kind, pool=False, orgs=[uuid7()])  # another organization
    pooled = _put(desk, reader, kind, pool=True, orgs=[])
    _put(desk, writer, kind)  # measure only
    # each with the organizations it is released for (ADR-788)
    row = {"subscription_id": named, "owner_id": writer.id, "orgs": [org]}
    assert _shared(desk, device) == ([row] if kind == KIND else [])  # an older runner reads the first program's alone
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id",
        PROGRAM_PERSONAL,
        device.id,
    )
    assert _shared(desk, device) == [{**row, "kind": kind}]
    assert desk.client(device).get("/v1/device/state").json()["subscriptions"]["api"] == 11
    # the operator's pool reaches platform devices only, and only by the rule of the list (owner `operator`, granted
    # organization: `tests/platform/hub/usage/test_subscription_one_rule.py`); a device of an organization never hears
    # of it
    with desk.hub.pool.connection() as connection:
        told = store.shared_for(connection, UUID(device.id), [org], None, kinds=(kind,))
    assert pooled not in {row["subscription_id"] for row in told}
    # a device that cannot open the owner's key is not told
    assert _shared(desk, desk.stranger_device()) == []


@both_programs
def test_any_number_of_a_persons_records_serves_the_own_sessions(desk: Desk, kind: str) -> None:
    """ADR-1882, "Built: the own sessions as a use": the owner's own ID in the use, for several records at once, the
    first one too. A write that carries the use along says no `own`; the mark of the first record ends with its choice,
    and another member sees nothing of it."""
    writer, reader, device, org = desk.scene.writer, desk.scene.reader, desk.scene.device, desk.scene.org
    first = desk.record(writer, kind)
    first_id = str(first["header"]["id"])
    assert desk.put(writer, first, 0).status_code == 200
    alone = _put(desk, writer, kind, pool=False, orgs=[writer.id], own=True)
    both = _put(desk, writer, kind, pool=False, orgs=[org, writer.id], own=True)
    seen(desk.hub)  # the list names a record only with an outcome
    assert _row(writer, first_id)["primary"] is True  # it goes on serving the own sessions by its mark
    _announce(desk, OWN_RECORDS)
    _put(desk, writer, kind, version=2, record_id=first_id, pool=False, orgs=[writer.id], own=True)
    assert _row(writer, first_id)["primary"] is False
    desk.world.rows("UPDATE hub.device SET features = array_remove(features, %s) RETURNING id", OWN_RECORDS)
    _put(desk, writer, kind, version=2, record_id=alone, pool=False, orgs=[writer.id])
    assert _mirror(desk, alone) == [(False, [writer.id])]
    seen(desk.hub)
    assert [row["id"] for row in reader.browser.get("/v1/me/subscriptions").json()["shared"]] == [both]
    # a device is told only once its runner knows the use
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id",
        *(PROGRAM_PERSONAL, device.id),
    )
    assert {row["subscription_id"]: row["orgs"] for row in _shared(desk, device)} == {both: [org]}
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id",
        *(OWN_RECORDS, device.id),
    )
    told = {row["subscription_id"]: (row["orgs"], row["kind"]) for row in _shared(desk, device)}
    own = ([writer.id], kind)
    assert told == {first_id: own, alone: own, both: (sorted([org, writer.id]), kind)}
    assert _shared(desk, desk.stranger_device()) == []


def _announce(desk: Any, *features: str) -> None:
    """Every device announced `features`."""
    desk.world.rows("UPDATE hub.device SET features = features || %s::text[] RETURNING id", list(features))


@both_programs
def test_an_edit_of_the_first_record_never_costs_the_own_sessions(desk: Desk, kind: str) -> None:
    """ADR-1882, "Built: every action for every record": a new name, a note, a mailbox or a logout of the marked record
    is written by its ID with the use its mark stands for. While a device of the person runs the own sessions on the
    marked record alone, nothing is stored; a use without them is the person's choice and held back by no device."""
    writer, org = desk.scene.writer, desk.scene.org
    stored = "SELECT version, is_primary FROM hub.credential WHERE id = %s"

    def marked() -> str:
        first = desk.record(writer, kind)
        assert desk.put(writer, first, 0).status_code == 200
        return str(first["header"]["id"])

    def edit(record_id: str, *orgs: str, own: bool = True) -> Any:
        use: Json = {"pool": False, "orgs": list(orgs), **({"own": True} if own else {})}
        record = desk.record(writer, kind, record_id=record_id, version=2)
        body = {"record": record, "expected_version": 1, "use": use}
        return writer.browser.put(f"/v1/subscriptions/{record_id}", json=body)

    record_id = marked()
    _measured(desk, writer, kind, record_id)
    held = {"error": "conflict", "detail": {"reason": "own_sessions_device"}}
    # also beside an organization, and whatever the client says of it (`own`)
    for answer in (edit(record_id, writer.id), edit(record_id, writer.id, org), edit(record_id, writer.id, own=False)):
        assert (answer.status_code, answer.json()) == (409, held)
    assert desk.world.rows(stored, record_id) == [(1, True)]
    assert _mirror(desk, record_id) == []
    _announce(desk, OWN_RECORDS)
    answer = edit(record_id, writer.id)
    assert (answer.status_code, answer.json()) == (200, {"version": 2})
    assert desk.world.rows(stored, record_id) == [(2, False)]
    assert _mirror(desk, record_id) == [(False, [writer.id])]
    marks = "SELECT kind FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL"
    assert desk.world.rows(marks, record_id) == [("exhausted",)]
    assert desk.world.rows("SELECT unreadable FROM hub.subscription_quota WHERE credential_id = %s", record_id) == [
        (False,)
    ]
    # the person ends the own sessions: no device holds that back
    desk.world.rows("UPDATE hub.device SET features = array_remove(features, %s) RETURNING id", OWN_RECORDS)
    assert edit(marked(), org, own=False).status_code == 200
    # a device that gets no work at all, below the minimum runner version, holds nothing back either
    desk.world.rows("UPDATE hub.device SET runner_version = NULL RETURNING id")
    assert edit(marked(), writer.id).status_code == 200


@both_programs
def test_the_own_sessions_are_refused_without_their_person(desk: Any, kind: str) -> None:
    """`use.own` says that this write names the person: neither a use without it nor a record of an organization can."""
    studio = second_program._studio(desk)
    admin, pointer = studio.scene.admin, "/use/own"
    record_id = _created(studio, kind)

    def put(record: Json, version: int, orgs: list[str]) -> Any:
        body = {"record": record, "expected_version": version, "use": {"pool": False, "orgs": orgs, "own": True}}
        return admin.browser.put(f"/v1/subscriptions/{record_id}", json=body)

    second_program._refused(put(_own(studio, kind, record_id, 2), 1, [studio.org]), 400, "request_invalid", pointer)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, {"pool": False, "orgs": [studio.org]})
    refused = put(_orgs(studio, kind, record_id, 3), 2, [studio.org, admin.id])
    second_program._refused(refused, 400, "request_invalid", pointer)
    assert _moved_mirror(studio, record_id) == [(studio.org, False, [studio.org])]


# --- the use of a moved or newly logged-in record -----------------------------------------------------------------
#
# ADR-1882, "Amendment of 2026-12-27: both programs alike for a person", for the records of both agent programs.
# An older client names no `use` in a move and an older runner seals none in a login. The hub then releases nothing that
# a runner refuses: the mirror of a record that came back to a person ends, and an organization's record of the first
# program gets a mirror only from the client that names one or from a login of a runner that sealed it
# (`model.program_personal`). A record a person removed after it came back from the organization is not brought back by
# a login of the organization that was open.


def _own(studio: Studio, kind: str, record_id: str, version: int = 1) -> Json:
    """A version of the admin's own record of `kind`."""
    body = first_program._body() if kind == KIND else PROGRAM_LOGIN
    return dict(studio.desk.record(studio.scene.admin, kind, record_id=record_id, version=version, body=body))


def _orgs(studio: Studio, kind: str, record_id: str, version: int, author: Any = None) -> Json:
    """A version of the organization's record of `kind`."""
    author = author or studio.scene.admin
    if kind == KIND:
        return first_program._org_record(studio, record_id, version, author)
    return second_program._sealed(studio, author, record_id, version)


def _created(studio: Studio, kind: str) -> str:
    """A further record of the admin, stored without a use."""
    record_id = str(uuid7())
    stored = second_program._put(studio.scene.admin, _own(studio, kind, record_id), 0)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    return record_id


def _move(studio: Studio, direction: str, record: Json, version: int, use: Json | None = None) -> None:
    """The move of one record by the admin, its item with `use` as a client of today or without one as an older one."""
    record_id = record["header"]["id"]
    job, started = second_program._transfer(studio, studio.scene.admin, direction, record_id)
    assert started.status_code == 200, started.text
    moved = second_program._item(studio, studio.scene.admin, job, record, version - 1, use=use)
    assert moved.json() == {"state": "done", "version": version}, moved.text


def _moved_mirror(studio: Studio, record_id: str) -> list[tuple[Any, ...]]:
    query = "SELECT owner_id::text, pool, orgs FROM hub.subscription_use WHERE credential_id = %s"
    return studio.rows(query, record_id)


@both_programs
def test_an_older_client_brings_a_record_back_without_a_mirror(desk: Any, kind: str) -> None:
    """The organization's use does not follow the record to the person: no body the hub can read says it still holds."""
    studio = second_program._studio(desk)
    record_id = _created(studio, kind)
    default = {"pool": False, "orgs": [studio.org]}
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, default)
    assert _moved_mirror(studio, record_id) == [(studio.org, False, [studio.org])]
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3)
    assert _moved_mirror(studio, record_id) == []


@both_programs
def test_an_older_client_moves_a_record_to_an_organization(desk: Any, kind: str) -> None:
    """Every runner opens an organization's record of the second program without a use, so it serves the organization;
    one of the first program without a use is measured only until its admin names one, as before."""
    studio = second_program._studio(desk)
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    assert _moved_mirror(studio, record_id) == ([] if kind == KIND else [(studio.org, False, [studio.org])])


@both_programs
def test_the_first_record_moves_to_an_organization_with_all_it_has(desk: Any, kind: str) -> None:
    """ADR-1882, "Built: every action for every record": the marked record of either program moves like every other one.
    The reading and the used-up quota the hub kept by the person go with it, and back at the person it is there under
    its ID again."""
    studio = second_program._studio(desk)
    admin, record_id = studio.scene.admin, str(uuid7())
    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200
    _measured(desk, admin, kind, record_id)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, {"pool": False, "orgs": [studio.org]})
    held = "SELECT owner_id::text, is_primary, version FROM hub.credential WHERE id = %s"
    # the organization's first one of the second program is its primary record; the first program knows none there
    assert studio.rows(held, record_id) == [(studio.org, kind == SECOND, 2)]
    reading = "SELECT owner_id::text, unreadable, windows->0->>'used_percent' FROM hub.subscription_quota"
    [(owner, unreadable, used)] = studio.rows(reading + " WHERE credential_id = %s", record_id)
    assert (owner, unreadable, float(used)) == (studio.org, False, 100.0)
    marks = "SELECT kind FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL"
    assert studio.rows(marks, record_id) == [("exhausted",)]
    assert _moved_mirror(studio, record_id) == [(studio.org, False, [studio.org])]
    assert admin.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3)
    assert studio.rows(held, record_id) == [(admin.id, kind == SECOND, 3)]
    assert admin.browser.get(f"/v1/subscriptions/{record_id}").status_code == 200


def _login(studio: Studio, record_id: str) -> str:
    """The admin's `claude.login` of the organization's record on the scene's device; the request's ID."""
    admin = studio.scene.admin
    body = {"mode": "automatic", "subscription_id": record_id}
    envelope = studio.desk.request(admin, studio.scene.device, "claude.login", body=body)
    sent = admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


@pytest.mark.parametrize("announced", [True, False])
def test_a_login_of_a_new_first_program_record_is_mirrored_for_a_runner_that_sealed_its_use(
    desk: Any, announced: bool
) -> None:
    """A runner that announced `model.program_personal` seals the organization's use into a new record; an older one
    does not, and its record is measured only. A later login of a stored record leaves the mirror as it is."""
    studio = second_program._studio(desk)
    device = studio.scene.device
    if not announced:
        studio.execute(
            "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", PROGRAM_PERSONAL, device.id
        )
    record_id = str(uuid7())
    record = _orgs(studio, KIND, record_id, 1, device)
    stored = second_program._write(studio, record, 0, request_id=_login(studio, record_id))
    assert stored.json() == {"version": 1}, stored.text
    assert _moved_mirror(studio, record_id) == ([(studio.org, False, [studio.org])] if announced else [])
    studio.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record_id)  # its admin chose nobody
    again = second_program._write(
        studio, _orgs(studio, KIND, record_id, 2, device), 1, request_id=_login(studio, record_id)
    )
    assert again.json() == {"version": 2}, again.text
    assert _moved_mirror(studio, record_id) == []


@both_programs
def test_no_login_of_the_organization_brings_back_what_a_person_removed(desk: Any, kind: str) -> None:
    """The record moved back to the person, who removed it: its deletion is in no audit of the organization, but in the
    history of the removed rows. A login of the first program that was open all the time stores nothing; an open one of
    the second program holds the move up (`in_use`), and a new one cannot name the record."""
    studio = second_program._studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    request_id = _login(studio, record_id) if kind == KIND else ""
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3)
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    with studio.hub.pool.connection() as connection:
        assert records.removed(connection, records.Owner(UUID(studio.org), records.ORG), UUID(record_id))
        assert not records.removed(connection, records.Owner(UUID(studio.org), records.ORG), UUID(str(uuid7())))
    if kind == SECOND:
        refused = second_program._ask(studio, admin, record_id)[1]
        second_program._refused(refused, 400, "request_invalid", "/slot")
    else:
        for version in (1, 3):
            late = _orgs(studio, kind, record_id, version, device)
            answer = second_program._write(studio, late, version - 1, request_id=request_id)
            second_program._refused(answer, 403, "forbidden")
    assert studio.rows("SELECT 1 FROM hub.credential WHERE id = %s", record_id) == []
