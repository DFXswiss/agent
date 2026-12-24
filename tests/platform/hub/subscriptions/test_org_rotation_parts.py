"""ADR-1882, "Built: a limit per program" point 5, through the real hub: the rotation of an organization's credential
key with its records uploaded in parts (`orgowned.put_rotation_records`, `orgowned.finish_rotation`). An upload changes
nothing the organization reads; its end switches the key and every record at once or changes nothing."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.subscriptions import jobs, orgowned, verdict
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions import test_org_kas as kas
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _rotation_state
from tests.platform.hub.subscriptions.test_org_program_manage import (
    KIND,
    UNCHECKED,
    _created,
    _list,
    _primary,
    _put,
    _refused,
    _sealed,
    _studio,
)

Json = dict[str, Any]
FIRST = first_program.KIND


def _again(studio: Studio, record_id: str, version: int = 2, epoch: int = 2, *, by: Any = None, **body: Any) -> Json:
    """The record of the organization sealed under the key of `epoch`."""
    [(kind,)] = studio.rows("SELECT kind FROM hub.credential WHERE id = %s", record_id) or [(KIND,)]
    return studio.desk.record(
        studio.org_actor, kind, record_id=record_id, version=version, epoch=epoch, author=by or studio.scene.admin,
        key=studio.org_key(epoch), body=body or (PROGRAM_LOGIN if kind == KIND else first_program._body()),
    )  # fmt: skip


def _upload(studio: Studio, rotation: str, records: list[Json], epoch: int = 2, *, by: Any = None, **extra: Any) -> Any:
    url = f"/v1/orgs/{studio.org}/credentials/rotations/{rotation}/records"
    return (by or studio.scene.admin).browser.post(url, json={"epoch": epoch, "records": records}, **extra)


def _finish(studio: Studio, rotation: str, epoch: int = 2, *, by: Any = None, readers: list[Any] | None = None) -> Any:
    scene, caller = studio.scene, by or studio.scene.admin
    readers = readers or [scene.device, scene.other_device, scene.admin]
    wraps = [studio.wrap(caller, epoch, reader) for reader in readers]
    url = f"/v1/orgs/{studio.org}/credentials/rotations/{rotation}/finish"
    return caller.browser.post(url, json={"epoch": epoch, "wraps": wraps})


def _uploaded(studio: Studio) -> int:
    return int(studio.rows("SELECT count(*) FROM hub.org_rotation_record")[0][0])


def _held(studio: Studio) -> list[str]:
    """A record of each kind: the primary and a further one of the second program and one of the first."""
    return [_primary(studio), _created(studio), first_program._created(studio)]


def test_the_end_switches_the_key_and_every_record_at_once(desk: Any) -> None:
    """Until the end the organization reads what it read before; then every record is the uploaded one."""
    studio = _studio(desk)
    held = _held(studio)
    before, listed = _rotation_state(studio), _list(studio, query="?records=sealed")
    rotation, sealed = str(uuid7()), [_again(studio, record_id) for record_id in held]
    assert _upload(studio, rotation, sealed[:2]).json() == {"records": 2}
    assert _upload(studio, rotation, sealed[2:]).json() == {"records": 1}
    assert (_rotation_state(studio), _list(studio, query="?records=sealed")) == (before, listed)
    done = _finish(studio, rotation)
    assert (done.status_code, done.json()) == (200, {"epoch": 2, "records": 3}), done.text
    assert studio.org_epoch() == 2
    for record in sealed:
        path = f"/v1/subscriptions/{record['header']['id']}"
        assert studio.scene.admin.browser.get(path).json()["record"] == record
    (_, actor, _device, _kind, _target, detail) = studio.audit("credential.rotate")[-1]
    assert (str(actor), detail) == (studio.scene.admin.id, {"epoch": 2, "records": 3, "owner_kind": "org"})
    # a repeat of the end finds the epoch reached, as a repeat of the rotation in one request does
    again = _finish(studio, rotation)
    assert (again.status_code, again.json()["detail"]) == (409, {"expected": 3})
    # the used upload goes with the next pass of the job, and nothing of the organization with it
    context = desk.hub.app.state.hub
    assert (jobs.prune_rotations(context), _uploaded(studio)) == (3, 0)
    assert jobs.prune_rotations(context) == 0
    assert {row[0] for row in studio.rows("SELECT epoch FROM hub.credential WHERE owner_id = %s", studio.org)} == {2}


def test_an_incomplete_or_stale_upload_changes_nothing(desk: Any) -> None:
    """A record never uploaded, one stored since, one renewed since and one removed since each refuse the end."""
    studio = _studio(desk)
    admin, held = studio.scene.admin, _held(studio)
    rotation = str(uuid7())

    def refused() -> None:
        before = _rotation_state(studio)
        _refused(_finish(studio, rotation), 409, "version_conflict")
        assert _rotation_state(studio) == before

    refused()  # nothing uploaded
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held[:2]]).status_code == 200
    refused()  # one missing
    assert _upload(studio, rotation, [_again(studio, held[2])]).status_code == 200
    late = _created(studio)
    refused()  # one stored since
    assert admin.browser.delete(f"/v1/subscriptions/{late}").status_code == 200
    assert _put(admin, _sealed(studio, admin, held[1], 2), 1).status_code == 200
    refused()  # one renewed since
    # the client starts again: its new upload takes the place of the former one
    rotation = str(uuid7())
    sealed = [_again(studio, held[0]), _again(studio, held[1], 3), _again(studio, held[2])]
    assert _upload(studio, rotation, sealed).status_code == 200
    assert _uploaded(studio) == 3
    assert admin.browser.delete(f"/v1/subscriptions/{held[0]}").status_code == 200
    refused()  # one removed since


def test_an_upload_belongs_to_its_rotation_its_writer_and_the_writers_key(desk: Any, owner: Any) -> None:
    """Records of another rotation or of another admin, and records signed under a key the writer lost, never count."""
    studio = _studio(desk)
    scene, other = studio.scene, studio.promote(studio.scene.writer)
    readers = [scene.device, scene.other_device, scene.admin, other]
    held = _held(studio)
    rotation = str(uuid7())
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held]).status_code == 200
    _refused(_finish(studio, str(uuid7()), readers=readers), 409, "version_conflict")
    _refused(_finish(studio, rotation, by=other, readers=readers), 409, "version_conflict")
    # the second admin's upload under the same ID stands beside the first one's
    theirs = [_again(studio, record_id, by=other) for record_id in held]
    assert _upload(studio, rotation, theirs, by=other).status_code == 200
    assert _uploaded(studio) == 6
    # the hub's own role may not change an uploaded row
    owner.execute(
        "UPDATE hub.org_rotation_record SET author_key = %s WHERE author_id = %s", (bytes(32), scene.admin.id)
    )
    _refused(_finish(studio, rotation, readers=readers), 409, "version_conflict")
    assert studio.org_epoch() == 1
    assert _finish(studio, rotation, by=other, readers=readers).json() == {"epoch": 2, "records": 3}


def test_a_part_is_judged_as_a_record_of_a_rotation(desk: Any) -> None:
    """Every refusal of a part stores nothing of it; the same part again changes nothing."""
    studio = _studio(desk)
    record_id, second = _created(studio), _created(studio)
    rotation, record = str(uuid7()), _again(studio, record_id)
    forged = {**record, "sig": _again(studio, second)["sig"]}
    foreign = _again(studio, str(uuid7()))
    for records, code, error in (
        ([record, record], 409, "version_conflict"),  # twice in one part
        ([_again(studio, second), foreign], 409, "version_conflict"),  # one the organization does not hold
        ([_again(studio, record_id, 3)], 409, "version_conflict"),  # not its next version
        ([forged], 401, "signature_invalid"),
        ([_again(studio, record_id, epoch=3)], 400, "epoch_stale"),
        ([_again(studio, record_id, by=studio.scene.writer)], 401, "signature_invalid"),  # another author
    ):
        _refused(_upload(studio, rotation, records), code, error)
        assert _uploaded(studio) == 0
    wrong = _upload(studio, rotation, [_again(studio, record_id, epoch=3)], 3)
    assert (wrong.status_code, wrong.json()["detail"]) == (409, {"expected": 2})
    assert _upload(studio, rotation, [record]).json() == {"records": 1}
    anew = [_again(studio, record_id), _again(studio, second)]  # the first sealed anew: other bytes than it holds
    _refused(_upload(studio, rotation, anew), 409, "version_conflict")
    assert _uploaded(studio) == 1  # nothing of the refused part, the new record beside it neither
    assert _upload(studio, rotation, [record]).json() == {"records": 1}  # a repeat after a lost answer
    _refused(_upload(studio, rotation, [_again(studio, record_id, name="Seat 9")]), 409, "version_conflict")
    assert _uploaded(studio) == 1


def test_the_rights_are_those_of_the_rotation_in_one_request(desk: Any) -> None:
    """A member that is no admin learns nothing (404), also on the end; an admin's agent paired to a session is refused
    while the organization holds its KAS login (`human_only`)."""
    studio = _studio(desk)
    scene, record_id, rotation = studio.scene, _created(studio), str(uuid7())
    for answer in (
        _upload(studio, rotation, [_again(studio, record_id, by=scene.reader)], by=scene.reader),
        _finish(studio, rotation, by=scene.reader),
    ):
        assert (answer.status_code, answer.json()) == (404, {"error": "not_found"})
    kas._stored(studio)
    session = kas._in_session(studio, admin_agent(desk).actor)
    for answer in (
        _upload(studio, rotation, [_again(studio, record_id, by=session)], by=session),
        _finish(studio, rotation, by=session),
    ):
        assert (answer.status_code, answer.json()) == (403, kas.HUMAN_ONLY)
    assert (_uploaded(studio), studio.org_epoch()) == (0, 1)


def test_one_request_takes_222_records_and_names_the_way_for_more(desk: Any) -> None:
    """The rotation in one request keeps its bound; beyond it the refusal says that the records come in parts."""
    studio = _studio(desk)
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    assert orgowned.MAX_ROTATED == 222
    record = _again(studio, _created(studio))
    body = {"epoch": 2, "wraps": [studio.wrap(studio.scene.admin, 2, reader) for reader in readers]}
    url = f"/v1/orgs/{studio.org}/credentials/rotate"
    more = studio.scene.admin.browser.post(url, json={**body, "records": [record] * 223}, extensions=UNCHECKED)
    assert more.json() == {"error": "size_exceeded", "detail": {"reason": "rotation_in_parts"}}
    _refused(_key_epoch(studio, 2, readers, [record] * 222), 409, "version_conflict")  # judged, not counted out
    assert _key_epoch(studio, 2, readers, [record]).json() == {"epoch": 2, "records": 1}


def test_an_unfinished_upload_is_removed_after_an_hour(desk: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    studio = _studio(desk)
    held, rotation = _held(studio), str(uuid7())
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held]).status_code == 200
    context = desk.hub.app.state.hub
    assert (jobs.prune_rotations(context), _uploaded(studio)) == (0, 3)
    age = orgowned.UPLOAD_KEPT + timedelta(seconds=1)
    owner.execute("UPDATE hub.org_rotation_record SET created_at = created_at - %s", (age,))
    monkeypatch.setattr(orgowned, "PRUNE_ROWS", 2)  # more than one statement
    assert (jobs.prune_rotations(context), _uploaded(studio)) == (3, 0)
    _refused(_finish(studio, rotation), 409, "version_conflict")
    assert studio.org_epoch() == 1


def test_a_restart_during_an_upload_leaves_no_check_to_the_requests(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The step before the first request checks the uploaded records as well, so the first list after the end checks
    none; the list shows every record as before."""
    studio = _studio(desk)
    held, rotation = _held(studio), str(uuid7())
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held]).status_code == 200
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    context = desk.hub.app.state.hub
    assert verdict.warm(lambda: transaction(context.pool), context.config.platform_root_key) == 3
    assert _finish(studio, rotation).status_code == 200
    checked: list[bytes] = []
    original = verdict.verify_stored

    def counted(header: object, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
        checked.append(sig)
        return original(header, ct, sig, key)

    monkeypatch.setattr(verdict, "verify_stored", counted)
    found = _list(studio)
    assert checked == []
    assert (len(found["subscriptions"]), len(found["program_records"])) == (1, 2)
