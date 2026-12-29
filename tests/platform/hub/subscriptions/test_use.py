"""U-HUB-subscriptions (ADR-090 section 3): the plaintext mirror of a further subscription's use, set with `PUT
/v1/subscriptions/{id}` `use`, and the subscriptions a device is told about in `GET /v1/device/state`
`subscriptions.shared` (by the one rule of the list, ADR-788: an organization it serves, or the operator's pool on a
platform device, and only owners whose `CK` it holds; each with the organizations it is released for). Below
them the use of a record that comes to an organization or goes back to a person."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.credentials import records
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import OWN_RECORDS, OWN_WORDS, PROGRAM_PERSONAL
from agent_hub.models import limits, quotas
from agent_hub.models.own_quotas import own_quotas
from agent_hub.requests.store import expire_due
from agent_hub.sessions import model_retry
from agent_hub.subscriptions import order, store
from agent_hub.subscriptions.reported import by_owner
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscription_addresses import org_address
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_org_program_manage as second_program
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.kind_cases import each_kind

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


@both_programs
def test_a_login_by_the_id_continues_the_owners_waiting_tasks_and_an_edit_does_not(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A new login in the record is told to `model_retry.after_own_record`; neither the repeat of the stored bytes nor
    a write that says the login stayed is one."""
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(
        model_retry, "after_own_record", lambda _c, owner, stored, *_rest: told.append((str(owner), stored))
    )
    writer = desk.scene.writer
    record_id = _put(desk, writer, kind, pool=False, orgs=[])
    assert told == [(writer.id, kind)]
    path = f"/v1/subscriptions/{record_id}"
    login = {"record": desk.record(writer, kind, record_id=record_id, version=2), "expected_version": 1}
    for _ in range(2):
        assert writer.browser.put(path, json=login).json() == {"version": 2}
        assert told == [(writer.id, kind)] * 2
    edit = {"record": desk.record(writer, kind, record_id=record_id, version=3), "expected_version": 2}
    assert writer.browser.put(path, json={**edit, "same_login": True}).json() == {"version": 3}
    assert told == [(writer.id, kind)] * 2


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
    _put(desk, writer, kind, version=2, record_id=first_id, pool=False, orgs=[writer.id], own=True)
    assert _row(writer, first_id)["primary"] is False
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
    answer = moved.json()
    left = answer.pop("own_sessions", None)  # only a way back that leaves the own sessions without a login says so
    assert answer == {"state": "done", "version": version}, moved.text
    assert left is None or (left is False and direction == "to_user")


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
@pytest.mark.parametrize("named", ["organizations", "pool", "person", "unnamed"])
def test_a_record_with_a_chosen_use_comes_back_as_a_further_one(desk: Any, kind: str, named: str) -> None:
    """ADR-1882: a chosen use ends the mark, so a record whose use names anybody is no primary one when it comes back,
    although the person holds none: as one it would serve its owner's sessions alone (`shared.RELEASABLE`). In doubt -
    an older client names no use - it is a further one as well."""
    studio = second_program._studio(desk)
    admin, elsewhere = studio.scene.admin, str(uuid7())
    use: Json = {
        "organizations": {"pool": False, "orgs": [studio.org, elsewhere]},
        "pool": {"pool": True, "orgs": []},
        "person": {"pool": False, "orgs": [admin.id]},
        "unnamed": {"pool": False, "orgs": []},
    }[named]
    record_id = str(uuid7())
    stored = second_program._put(admin, _own(studio, kind, record_id), 0, use=use)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, use)
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3, None if named == "unnamed" else use)
    query = "SELECT owner_id::text, is_primary FROM hub.credential WHERE id = %s"
    assert studio.rows(query, record_id) == [(admin.id, False)]
    if named == "unnamed":
        return
    [(owner, pool, orgs)] = _moved_mirror(studio, record_id)
    assert (owner, pool, sorted(orgs)) == (admin.id, use["pool"], sorted(use["orgs"]))
    if named == "organizations":  # the members of the organization keep it
        seen(desk.hub)
        shared = studio.scene.reader.browser.get("/v1/me/subscriptions").json()["shared"]
        assert [row["id"] for row in shared] == [record_id]


@both_programs
def test_the_reading_and_the_used_up_marks_of_a_primary_record_move_with_it(desk: Any, kind: str) -> None:
    """What the hub keeps under the owner of a person's primary record goes to the record's ID when it moves to the
    organization, so no session is placed on a used-up login there, and back to the owner when it returns as the
    primary one; a second move finds each mark once."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, nobody = studio.scene.admin, {"pool": False, "orgs": []}
    record_id = str(uuid7())
    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200
    _measured(desk, admin, kind, record_id)
    seen(desk.hub)
    before = _row(admin, record_id)
    assert (before["primary"], before["reading"]["windows"][0]["used_percent"]) == (True, 100)
    own_key = limits.own_key(admin.id, None if kind == KIND else "openai")

    def holding(key: str) -> int:
        marks = (
            "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted' AND ended_at IS NULL"
            " AND until > %s"
        )
        [(count,)] = studio.rows(marks, key, studio.hub.clock())
        return int(count)

    reading = "SELECT owner_id::text, windows->0->>'used_percent' FROM hub.subscription_quota WHERE credential_id = %s"
    for version in (2, 4):
        _move(studio, "to_org", _orgs(studio, kind, record_id, version), version, {"pool": False, "orgs": [studio.org]})
        [(owner, used)] = studio.rows(reading, record_id)
        assert (owner, float(used), holding(record_id)) == (studio.org, 100, 1)
        _move(studio, "to_user", _own(studio, kind, record_id, version + 1), version + 1, nobody)
        assert (holding(own_key), holding(record_id)) == (1, 0)
        seen(desk.hub)
        after = _row(admin, record_id)
        assert (after["primary"], after["reading"]) == (True, before["reading"])


def _read(
    studio: Studio,
    kind: str,
    record_id: str,
    owner: str,
    at: datetime,
    *,
    worked: bool = False,
    windows: Json | None = None,
    whole: bool = True,
) -> None:
    """A reading of the record at `at`, refused or one that `worked` with the use of its `windows`, a complete one or
    not (`whole`), kept where the hub keeps it: with the person (`by_owner`) or with the record."""
    used = windows or {}
    device, own = UUID(studio.scene.device.id), owner == studio.scene.admin.id
    if by_owner(kind, own):
        if worked:
            with storing(studio.hub.pool) as connection:
                order.worked(connection, owner, at, device, [(*item, None, None) for item in used.items()], whole=whole)
        else:
            with storing(studio.hub.pool) as connection:
                order.refused(connection, owner, at, device)
        return
    named = [{"window": name, "used_percent": value, **RESET} for name, value in used.items()] if worked else None
    kept: Json = {"owner": UUID(owner), "windows": named, "fetched_at": at, "device": device}
    whole = whole and worked
    with storing(studio.hub.pool) as connection:
        if kind in store.KIND_FAMILIES:
            family = BY_KIND[kind].family
            store.store_family_reading(connection, family=family, record=UUID(record_id), whole=whole, **kept)
        else:
            store.store_reading(connection, subscription=UUID(record_id), whole_at=at if whole else None, **kept)


@each_kind()
def test_a_refusal_keeps_its_start_when_its_record_moves(desk: Any, subscription_kind: str) -> None:
    """The first refusal in a row stays its start in both directions, also after a further refusal in between; one after
    a reading that worked starts anew, whatever the record held from an earlier move."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, record_id, now = studio.scene.admin, str(uuid7()), studio.hub.clock()
    assert desk.put(admin, _own(studio, subscription_kind, record_id), 0).status_code == 200
    first, second, third, worked, again = (now - timedelta(minutes=minutes) for minutes in (50, 40, 30, 20, 10))

    def to_org(version: int) -> datetime:
        use = {"pool": False, "orgs": [studio.org]}
        _move(studio, "to_org", _orgs(studio, subscription_kind, record_id, version), version, use)
        stored = "SELECT owner_id::text, unreadable_since FROM hub.subscription_quota WHERE credential_id = %s"
        [(owner, since)] = studio.rows(stored, record_id)
        assert owner == studio.org
        return cast("datetime", since)

    def to_user(version: int) -> str:
        nobody: Json = {"pool": False, "orgs": []}
        _move(studio, "to_user", _own(studio, subscription_kind, record_id, version), version, nobody)
        with storing(studio.hub.pool) as connection:
            found, _older = own_quotas(connection, UUID(admin.id), now)
        family = BY_KIND[subscription_kind].family
        return str(next(entry["unreadable"]["since"] for entry in found if entry["provider"] == family))

    _read(studio, subscription_kind, record_id, admin.id, first)
    _read(studio, subscription_kind, record_id, admin.id, second)
    assert to_org(2) == first
    _read(studio, subscription_kind, record_id, studio.org, third)
    assert to_user(3) == format_time(first)
    _read(studio, subscription_kind, record_id, admin.id, worked, worked=True)
    _read(studio, subscription_kind, record_id, admin.id, again)
    assert to_org(4) == again
    assert to_user(5) == format_time(again)


@each_kind()
@pytest.mark.parametrize("late", ["person", "organization", "back"])
def test_a_late_reading_counts_the_same_after_its_record_moved(desk: Any, subscription_kind: str, late: str) -> None:
    """Refusals at two times, then a reading that worked between them arrives late: before the record moves, with the
    organization, or after its way back. The newest refusal is the start each time, since the move carries both times
    of the refusal; a reading that worked after the newest one ends it."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, record_id, now = studio.scene.admin, str(uuid7()), studio.hub.clock()
    kind = subscription_kind
    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200
    first, between, newest, worked = (now - timedelta(minutes=minutes) for minutes in (50, 40, 30, 20))

    def reading() -> Any:
        with storing(studio.hub.pool) as connection:
            primary = store.owner_records(connection, UUID(admin.id), kind)
            owner = admin.id if primary else studio.org
            found = store.reading_of(connection, UUID(record_id), UUID(owner), by_owner(kind, bool(primary)))
            since = None
            if primary:
                entries, _older = own_quotas(connection, UUID(admin.id), now)
                entry = next(row for row in entries if row["provider"] == BY_KIND[kind].family)
                since = entry["unreadable"] and entry["unreadable"]["since"]
            else:
                [(kept,)] = studio.rows(
                    "SELECT unreadable_since FROM hub.subscription_quota WHERE credential_id = %s", record_id
                )
                since = None if kept is None else format_time(kept)
        assert found is not None
        return found["unreadable"], found["fetched_at"], since

    before, after = ((True, format_time(newest), format_time(start)) for start in (first, newest))
    _read(studio, kind, record_id, admin.id, first)
    _read(studio, kind, record_id, admin.id, newest)
    assert reading() == before
    if late == "person":
        _read(studio, kind, record_id, admin.id, between, worked=True)
        assert reading() == after
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, {"pool": False, "orgs": [studio.org]})
    assert reading() == (after if late == "person" else before)
    if late == "organization":
        _read(studio, kind, record_id, studio.org, between, worked=True)
        assert reading() == after
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3, {"pool": False, "orgs": []})
    assert reading() == (before if late == "back" else after)
    if late == "back":
        _read(studio, kind, record_id, admin.id, between, worked=True)
        assert reading() == after
    _read(studio, kind, record_id, admin.id, worked, worked=True)
    with storing(studio.hub.pool) as connection:
        entries, _older = own_quotas(connection, UUID(admin.id), now)
    assert all(entry["unreadable"] is None for entry in entries)


@each_kind()
def test_the_windows_count_the_same_after_their_record_moved(desk: Any, subscription_kind: str) -> None:
    """A move carries the time of each window and of the newest complete reading in both directions, so a report that
    arrives after it changes the same windows as before it."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, record_id, now, kind = studio.scene.admin, str(uuid7()), studio.hub.clock(), subscription_kind
    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200

    def read(owner: str, minutes: int, whole: bool, **windows: float) -> None:
        used = {name.replace("__", ":"): value for name, value in windows.items()}
        at = now - timedelta(minutes=minutes)
        _read(studio, kind, record_id, owner, at, worked=True, windows=used, whole=whole)

    def shown() -> tuple[Json, bool]:
        """The windows of the record's reading and whether they leave the subscription usable."""
        with storing(studio.hub.pool) as connection:
            primary = bool(store.owner_records(connection, UUID(admin.id), kind))
            owner = UUID(admin.id if primary else studio.org)
            found = store.reading_of(connection, UUID(record_id), owner, by_owner(kind, primary))
        assert found is not None
        used = {item["window"]: item["used_percent"] for item in found["windows"]}
        return used, quotas.subscription_state(found["windows"], now) is None

    read(admin.id, 50, whole=True, five_hour=10, seven_day=100)
    read(admin.id, 30, whole=False, five_hour=20)
    before = ({"five_hour": 20, "seven_day": 100}, False)
    assert shown() == before
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, {"pool": False, "orgs": [studio.org]})
    assert shown() == before
    # a late complete reading between the two: the week, which it left out, was older, the 5 hours are newer
    read(studio.org, 40, whole=True, five_hour=12, weekly__Fable=50)
    after = ({"five_hour": 20, "weekly:Fable": 50}, True)
    assert shown() == after
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3, {"pool": False, "orgs": []})
    assert shown() == after
    read(admin.id, 45, whole=False, seven_day=100)  # older than the complete reading that left it out
    assert shown() == after
    read(admin.id, 20, whole=True, five_hour=5)
    assert shown() == ({"five_hour": 5}, True)


@each_kind()
@pytest.mark.parametrize("way", ["released", "moved"])
def test_a_record_that_leaves_its_owner_brings_back_no_ended_window(
    desk: Any, subscription_kind: str, way: str
) -> None:
    """A record holds a used-up week of one model and becomes the primary one of a person. The hub before the time of a
    complete reading keeps a refusal and then a reading without that week, and names no time for either. When the
    record is no primary one any more, whether its owner releases it or it moves, it shows that reading alone: what the
    record still held from before is over."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, record_id, now, kind = studio.scene.admin, str(uuid7()), studio.hub.clock(), subscription_kind
    use: Json = {"pool": False, "orgs": [studio.org]}
    before, refused, after = (now - timedelta(minutes=minutes) for minutes in (50, 40, 30))
    ended: Json = {"five_hour": 10, "weekly:Fable": 100}
    present: Json = {"five_hour": 5, "seven_day": 21}

    def older_hub() -> None:
        studio.execute("UPDATE hub.quota_snapshot SET whole_at = NULL, mark = NULL WHERE owner_id = %s", admin.id)
        studio.execute(
            "UPDATE hub.subscription_quota SET whole_at = NULL, windows_at = NULL, mark = NULL"
            " WHERE credential_id = %s",
            record_id,
        )

    def shown() -> Json:
        with storing(studio.hub.pool) as connection:
            found = records.load_identity(connection, UUID(record_id), kind)
            assert found is not None
            reading = store.reading_of(connection, found.id, found.owner.id, by_owner(kind, found.primary))
        assert reading is not None
        return {item["window"]: item["used_percent"] for item in reading["windows"]}

    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, use)
    _read(studio, kind, record_id, studio.org, before, worked=True, windows=ended)
    older_hub()
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3, {"pool": False, "orgs": []})
    assert shown() == ended
    _read(studio, kind, record_id, admin.id, refused)
    _read(studio, kind, record_id, admin.id, after, worked=True, windows=present)
    older_hub()
    assert shown() == present
    if way == "released":
        named = [org_address(studio.org)]
        released = second_program._put(
            admin, _own(studio, kind, record_id, 4), 3, use=use, addresses=named, same_login=True
        )
        assert (released.status_code, released.json()) == (200, {"version": 4}), released.text
    else:
        _move(studio, "to_org", _orgs(studio, kind, record_id, 4), 4, use)
    assert shown() == present


_REPORTED = (
    "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
    " VALUES (%s, %s, %s, true, %s, %s) ON CONFLICT (owner_id) DO UPDATE SET until = EXCLUDED.until"
)
_REPORTED_MARKS = (
    "SELECT reason, session_id, org_id::text, device_id::text, until FROM hub.access_limit"
    " WHERE access_key = %s AND kind = 'exhausted' AND ended_at IS NULL"
)


@both_programs
@pytest.mark.parametrize("way", ["released", "moved"])
@pytest.mark.parametrize("known", [True, False])
def test_a_limit_an_older_runner_reported_goes_with_the_primary_record(
    desk: Any, *, known: bool, way: str, kind: str
) -> None:
    """Follow-up to #4174: a runner from before the central limits reports the limit of the owner's own subscription by
    its owner (`hub.quota_limit`), for the first program alone. When that record is no primary one any more the limit
    holds for the record (a mark by its ID, which a free reading ends) and the owner's observation ends, so no session
    is placed on a used-up login and a next login of the owner is not taken for used up. A record of the second program
    has no such report and leaves the first one's alone."""
    studio = second_program._studio(desk)
    for device in (studio.scene.device, studio.scene.other_device):  # else it stays a further one on its way back
        second_program._announce(studio, device, OWN_WORDS)
    admin, device, record_id = studio.scene.admin, studio.scene.device, str(uuid7())
    assert desk.put(admin, _own(studio, kind, record_id), 0).status_code == 200
    now = studio.hub.clock()
    until = now + timedelta(hours=2) if known else None
    report = (admin.id, now - timedelta(hours=1), until, device.id, now)
    studio.execute(_REPORTED, *report)
    use: Json = {"pool": False, "orgs": [studio.org]}
    if way == "released":
        named = [org_address(studio.org)]
        released = second_program._put(
            admin, _own(studio, kind, record_id, 2), 1, use=use, addresses=named, same_login=True
        )
        assert (released.status_code, released.json()) == (200, {"version": 2}), released.text
    else:
        _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, use)
    first = kind == KIND
    mark = ("retry_after", None, studio.org, device.id, until)
    assert studio.rows(_REPORTED_MARKS, record_id) == ([mark] if first else [])
    left = "SELECT until FROM hub.quota_limit WHERE owner_id = %s"
    assert studio.rows(left, admin.id) == [(studio.hub.clock() if first else until,)]
    if way == "moved":
        # back as the primary one: what was reported of the record between the two is over, its own mark holds again
        studio.execute(_REPORTED, *report)
        _move(studio, "to_user", _own(studio, kind, record_id, 3), 3, {"pool": False, "orgs": []})
        assert studio.rows(left, admin.id) == [(studio.hub.clock() if first else until,)]
        key = limits.own_key(admin.id, None if first else "openai")
        assert studio.rows(_REPORTED_MARKS, key) == ([mark] if first else [])
        assert studio.rows(_REPORTED_MARKS, record_id) == []
    elif first:
        with storing(studio.hub.pool) as connection:
            assert limits.read(connection, record_id, now + timedelta(minutes=1), full=False) == 1


@both_programs
def test_an_older_client_moves_a_record_to_an_organization(desk: Any, kind: str) -> None:
    """Every runner opens an organization's record of the second program without a use, so it serves the organization;
    one of the first program without a use is measured only until its admin names one, as before."""
    studio = second_program._studio(desk)
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    assert _moved_mirror(studio, record_id) == ([] if kind == KIND else [(studio.org, False, [studio.org])])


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
    history of the removed rows. An open login of the organization holds the move up (`in_use`) for either program
    (`test_org_program_subscription.py`), and once it ended it stores nothing; a new one of the second program cannot
    name the record."""
    studio = second_program._studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    request_id = _login(studio, record_id) if kind == KIND else ""
    if request_id:
        job, started = second_program._transfer(studio, admin, "to_user", record_id)
        assert started.status_code == 200, started.text
        returned = _own(studio, kind, record_id, 3)
        held = second_program._item(studio, admin, job, returned, 2)
        assert (held.status_code, held.json()["detail"]) == (409, {"reason": "in_use"})
        with storing(studio.hub.pool) as connection:
            assert expire_due(connection, studio.hub.clock() + timedelta(hours=1), user_id=UUID(admin.id)) == 1
        assert second_program._item(studio, admin, job, returned, 2).json() == {
            "state": "done",
            "version": 3,
            "own_sessions": False,
        }
    else:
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
