"""ADR-1882, "Amendment of 2026-12-27: both programs alike for a person", through the real hub: the use mirror of a
subscription that comes to an organization or goes back to a person, for the records of both agent programs.

An older client names no `use` in a move and an older runner seals none in a login. The hub then releases nothing that
a runner refuses: the mirror of a record that came back to a person ends, and an organization's record of the first
program gets a mirror only from the client that names one or from a login of a runner that sealed it
(`model.program_personal`). A record a person removed after it came back from the organization is not brought back by a
login of the organization that was open."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PROGRAM_PERSONAL
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_org_program_manage as second_program

FIRST, SECOND = "claude_subscription", "openai_subscription"
Json = dict[str, Any]
both_programs = pytest.mark.parametrize("kind", [FIRST, SECOND])


def _own(studio: Studio, kind: str, record_id: str, version: int = 1) -> Json:
    """A version of the admin's own record of `kind`."""
    body = first_program._body() if kind == FIRST else PROGRAM_LOGIN
    return dict(studio.desk.record(studio.scene.admin, kind, record_id=record_id, version=version, body=body))


def _orgs(studio: Studio, kind: str, record_id: str, version: int, author: Any = None) -> Json:
    """A version of the organization's record of `kind`."""
    author = author or studio.scene.admin
    if kind == FIRST:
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


def _mirror(studio: Studio, record_id: str) -> list[tuple[Any, ...]]:
    query = "SELECT owner_id::text, pool, orgs FROM hub.subscription_use WHERE credential_id = %s"
    return studio.rows(query, record_id)


@both_programs
def test_an_older_client_brings_a_record_back_without_a_mirror(desk: Any, kind: str) -> None:
    """The organization's use does not follow the record to the person: no body the hub can read says it still holds."""
    studio = second_program._studio(desk)
    record_id = _created(studio, kind)
    default = {"pool": False, "orgs": [studio.org]}
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2, default)
    assert _mirror(studio, record_id) == [(studio.org, False, [studio.org])]
    _move(studio, "to_user", _own(studio, kind, record_id, 3), 3)
    assert _mirror(studio, record_id) == []


@both_programs
def test_an_older_client_moves_a_record_to_an_organization(desk: Any, kind: str) -> None:
    """Every runner opens an organization's record of the second program without a use, so it serves the organization;
    one of the first program without a use is measured only until its admin names one, as before."""
    studio = second_program._studio(desk)
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    assert _mirror(studio, record_id) == ([] if kind == FIRST else [(studio.org, False, [studio.org])])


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
    record = _orgs(studio, FIRST, record_id, 1, device)
    stored = second_program._write(studio, record, 0, request_id=_login(studio, record_id))
    assert stored.json() == {"version": 1}, stored.text
    assert _mirror(studio, record_id) == ([(studio.org, False, [studio.org])] if announced else [])
    studio.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record_id)  # its admin chose nobody
    again = second_program._write(
        studio, _orgs(studio, FIRST, record_id, 2, device), 1, request_id=_login(studio, record_id)
    )
    assert again.json() == {"version": 2}, again.text
    assert _mirror(studio, record_id) == []


@both_programs
def test_no_login_of_the_organization_brings_back_what_a_person_removed(desk: Any, kind: str) -> None:
    """The record moved back to the person, who removed it: its deletion is in no audit of the organization, but in the
    history of the removed rows. A login of the first program that was open all the time stores nothing; an open one of
    the second program holds the move up (`in_use`), and a new one cannot name the record."""
    studio = second_program._studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    record_id = _created(studio, kind)
    _move(studio, "to_org", _orgs(studio, kind, record_id, 2), 2)
    request_id = _login(studio, record_id) if kind == FIRST else ""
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
