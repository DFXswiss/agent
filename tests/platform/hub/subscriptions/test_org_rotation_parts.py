"""ADR-1882, "Built: a limit per program" point 5, through the real hub: the rotation of an organization's credential
key with its records uploaded in parts (`orgowned.put_rotation_records`, `orgowned.finish_rotation`). An upload changes
nothing the organization reads; its end switches the key and every record at once or changes nothing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_hub.credentials.records import MAX_CT_CHARS, ORG, lock_owner
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http.routing import REQUEST_BODY_BYTES
from agent_hub.subscriptions import jobs, orgowned, verdict
from agent_hub.subscriptions.routes import RotateBody
from agent_platform import orgsubs
from agent_platform.errors import NEXT_FOR_REASON
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.seeding import storing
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


def slowest_in_parts(
    studio: Studio, epoch: int, records: list[Json], readers: list[Any], once: Callable[[Callable[[], None]], float]
) -> tuple[float, float]:
    """The rotation to `epoch` as the agent tool sends it with more than `orgowned.MAX_ROTATED` records, each request
    measured on its own by `once`: the slowest part and the end (the timing tests of a full organization)."""
    rotation = str(uuid7())

    def part(given: list[Json]) -> None:
        answer = _upload(studio, rotation, given, epoch)
        assert (answer.status_code, answer.json()) == (200, {"records": len(given)}), answer.text

    def end() -> None:
        answer = _finish(studio, rotation, epoch, readers=readers)
        assert (answer.status_code, answer.json()) == (200, {"epoch": epoch, "records": len(records)}), answer.text

    parts = [records[at : at + orgowned.MAX_PART] for at in range(0, len(records), orgowned.MAX_PART)]
    return max([once(lambda p=given: part(p)) for given in parts]), once(end)  # type: ignore[misc]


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


@pytest.mark.parametrize("way", ["at once", "in parts"])
def test_a_rotation_takes_the_claimed_renewals_of_its_records_along(desk: Any, way: str) -> None:
    """Each record holds the same login under the new key, so a device goes on with the renewal it claimed before
    (`agent_hub.credentials.claims.carry`); a claim of an earlier version ended before and stays behind."""
    studio = _studio(desk)
    scene, held = studio.scene, _held(studio)
    claims = "INSERT INTO hub.renewal_claim (credential_id, device_id, version, claimed_at) VALUES (%s, %s, %s, %s)"
    for record_id in held:
        studio.rows(f"{claims} RETURNING version", record_id, scene.device.id, 1, desk.hub.clock())
    sealed = [_again(studio, record_id) for record_id in held]
    if way == "at once":
        readers = [scene.device, scene.other_device, scene.admin]
        done = _key_epoch(studio, 2, readers, sealed)
    else:
        rotation = str(uuid7())
        assert _upload(studio, rotation, sealed).json() == {"records": 3}
        done = _finish(studio, rotation)
    assert done.status_code == 200, done.text
    assert studio.rows("SELECT version FROM hub.renewal_claim") == [(2,)] * 3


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
    owner.execute("UPDATE hub.org_rotation_record SET author_key = %s WHERE user_id = %s", (bytes(32), scene.admin.id))
    _refused(_finish(studio, rotation, readers=readers), 409, "version_conflict")
    assert studio.org_epoch() == 1
    assert _finish(studio, rotation, by=other, readers=readers).json() == {"epoch": 2, "records": 3}


def test_a_persons_agent_uploads_as_the_person(desk: Any) -> None:
    """The person and the person's own agent share one open upload: a new rotation of either removes the former one of
    both. Each finishes only the records signed with its own key; the audit row names the person and the agent."""
    studio = _studio(desk)
    scene, held = studio.scene, _held(studio)
    agent = admin_agent(desk).actor
    readers = [scene.device, scene.other_device, scene.admin, agent]
    mine, theirs = str(uuid7()), str(uuid7())
    sealed = [_again(studio, record_id) for record_id in held]
    assert _upload(studio, mine, sealed).status_code == 200
    signed = [_again(studio, record_id, by=agent) for record_id in held]
    # under the same rotation the records of the other key are other bytes than it holds
    _refused(_upload(studio, mine, signed, by=agent), 409, "version_conflict")
    _refused(_finish(studio, mine, by=agent, readers=readers), 409, "version_conflict")
    assert _upload(studio, theirs, signed, by=agent).status_code == 200
    assert studio.rows("SELECT DISTINCT user_id::text, rotation_id::text FROM hub.org_rotation_record") == [
        (scene.admin.id, theirs)
    ]
    _refused(_finish(studio, mine, readers=readers), 409, "version_conflict")  # the person's own upload is gone
    _refused(_finish(studio, theirs, readers=readers), 409, "version_conflict")  # signed with the agent's key
    assert studio.org_epoch() == 1
    assert _finish(studio, theirs, by=agent, readers=readers).json() == {"epoch": 2, "records": 3}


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


def test_one_request_takes_100_records_and_names_the_way_for_more(desk: Any) -> None:
    """The rotation in one request takes as many records as a part, since 222 took over 100 ms (M73); beyond them the
    refusal says that the records come in parts."""
    studio = _studio(desk)
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    assert orgowned.MAX_ROTATED == orgowned.MAX_PART == 100
    record = _again(studio, _created(studio))
    body = {"epoch": 2, "wraps": [studio.wrap(studio.scene.admin, 2, reader) for reader in readers]}
    url = f"/v1/orgs/{studio.org}/credentials/rotate"
    for count in (101, 222, 422):  # up to every record an organization can hold
        more = studio.scene.admin.browser.post(url, json={**body, "records": [record] * count}, extensions=UNCHECKED)
        assert more.json() == {"error": "size_exceeded", "detail": {"reason": "rotation_in_parts"}}
    beyond = studio.scene.admin.browser.post(url, json={**body, "records": [{}] * 423}, extensions=UNCHECKED)
    assert (beyond.status_code, beyond.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/records"]}},
    )
    assert studio.org_epoch() == 1
    _refused(_key_epoch(studio, 2, readers, [record] * 100), 409, "version_conflict")  # judged, not counted out
    assert _key_epoch(studio, 2, readers, [record]).json() == {"epoch": 2, "records": 1}


def test_one_request_takes_its_ciphertext_and_names_the_way_for_more(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound counts the characters of every ciphertext as they come: one more than it is refused like too many
    records, before a signature is checked, and changes nothing; exactly the bound switches the key."""
    studio = _studio(desk)
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    sealed = [_again(studio, record_id) for record_id in _held(studio)]
    total = sum(len(record["ct"]) for record in sealed)
    before, verified = _rotation_state(studio), orgowned._verified
    monkeypatch.setattr(orgowned, "MAX_ROTATED_CHARS", total - 1)
    monkeypatch.setattr(orgowned, "_verified", lambda *_given, **_named: pytest.fail("a signature was checked"))
    more = _key_epoch(studio, 2, readers, sealed)
    assert (more.status_code, more.json()) == (
        400,
        {"error": "size_exceeded", "detail": {"reason": "rotation_in_parts"}},
    )
    assert (_rotation_state(studio), studio.org_epoch()) == (before, 1)
    monkeypatch.setattr(orgowned, "_verified", verified)
    monkeypatch.setattr(orgowned, "MAX_ROTATED_CHARS", total)
    assert _key_epoch(studio, 2, readers, sealed).json() == {"epoch": 2, "records": 3}


def test_a_ciphertext_that_is_no_text_counts_nothing_and_is_refused(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other records fill the bound, so the wrong one is not refused for its size but by the check of the records,
    and nothing changes; with its ciphertext it passes the bound."""
    studio = _studio(desk)
    readers = [studio.scene.device, studio.scene.other_device, studio.scene.admin]
    first, *others = [_again(studio, record_id) for record_id in _held(studio)]
    monkeypatch.setattr(orgowned, "MAX_ROTATED_CHARS", sum(len(record["ct"]) for record in others))
    wraps = [studio.wrap(studio.scene.admin, 2, reader) for reader in readers]
    url, before = f"/v1/orgs/{studio.org}/credentials/rotate", _rotation_state(studio)
    without = {name: value for name, value in first.items() if name != "ct"}
    for wrong in (without, *({**first, "ct": value} for value in (None, 7, [first["ct"]], {"ct": first["ct"]}))):
        body = {"epoch": 2, "wraps": wraps, "records": [wrong, *others]}
        _refused(studio.scene.admin.browser.post(url, json=body, extensions=UNCHECKED), 400, "header_invalid")
        assert (_rotation_state(studio), studio.org_epoch()) == (before, 1)
    _refused(_key_epoch(studio, 2, readers, [first, *others]), 400, "size_exceeded")


def test_a_longer_list_is_refused_before_its_items_are_read() -> None:
    """The model ends at the first item too many: the wrong items behind it are not read, or each would be named."""
    assert orgowned.MAX_FULL == 422
    items: list[Any] = [*[{}] * 423, *[1] * 1000]
    with pytest.raises(ValidationError) as refused:
        RotateBody.model_validate({"epoch": 2, "wraps": [{}], "records": items})
    assert [(error["type"], error["loc"]) for error in refused.value.errors()] == [("too_long", ("records",))]


def test_an_upload_holds_at_most_its_bytes(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound counts the ciphertext of the whole upload, over all of its parts: exactly the bound is taken and
    switches the key, one byte less refuses the part that passes it and stores nothing of it."""
    studio = _studio(desk)
    held = _held(studio)
    sealed = [_again(studio, record_id) for record_id in held]
    total = sum(len(b64u_decode(record["ct"])) for record in sealed)
    monkeypatch.setattr(orgowned, "MAX_UPLOAD_BYTES", total - 1)
    rotation = str(uuid7())
    assert _upload(studio, rotation, sealed[:2]).status_code == 200
    refused = _upload(studio, rotation, sealed[2:])
    assert refused.status_code == 400
    assert refused.json() == {"error": "size_exceeded", "detail": {"reason": "rotation_too_large"}}
    assert (_uploaded(studio), studio.org_epoch()) == (2, 1)
    monkeypatch.setattr(orgowned, "MAX_UPLOAD_BYTES", total)
    # a new rotation counts only its own records: the first part removes those of the former one
    rotation = str(uuid7())
    assert _upload(studio, rotation, sealed[:2]).status_code == 200
    assert _upload(studio, rotation, sealed[2:]).status_code == 200
    assert _finish(studio, rotation).json() == {"epoch": 2, "records": 3}


def test_the_bounds_of_the_tool_are_those_of_the_hub() -> None:
    """The agent tool sends what the hub takes: the same counts, and a part whose body stays within the hub's default
    bound with every header, signature and the largest record it can hold; its text names the hub's bytes."""
    assert (orgsubs.ROTATED_AT_ONCE, orgsubs.PART_RECORDS) == (orgowned.MAX_ROTATED, orgowned.MAX_PART)
    assert orgsubs.PART_BYTES <= orgowned.MAX_ROTATED_CHARS  # what the tool sends in one request, the hub takes
    beside = 1024  # the header, the signature and the keys of one record
    assert orgsubs.PART_BYTES + orgsubs.PART_RECORDS * beside <= REQUEST_BODY_BYTES
    assert orgsubs.PART_BYTES >= MAX_CT_CHARS
    mebibytes = orgowned.MAX_UPLOAD_BYTES // (1024 * 1024)
    assert f"{mebibytes} MiB" in NEXT_FOR_REASON[("hub_refused", "rotation_too_large")]


def test_a_record_gone_between_the_read_and_the_write_of_the_end_changes_nothing(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end writes every record it judged or none: with an uploaded record gone after the read, the organization
    keeps its key and every record of before."""
    studio = _studio(desk)
    held, rotation = _held(studio), str(uuid7())
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held]).status_code == 200
    before = _rotation_state(studio)
    original = orgowned._switched

    def pruned(connection: Any, **given: Any) -> frozenset[str]:
        recipients = original(connection, **given)
        connection.execute("DELETE FROM hub.org_rotation_record WHERE credential_id = %s", (held[1],))
        return recipients

    monkeypatch.setattr(orgowned, "_switched", pruned)
    _refused(_finish(studio, rotation), 409, "version_conflict")
    assert (_rotation_state(studio), studio.org_epoch(), _uploaded(studio)) == (before, 1, 3)
    monkeypatch.setattr(orgowned, "_switched", original)
    assert _finish(studio, rotation).status_code == 200


def test_the_job_and_a_request_never_wait_for_each_others_rows(desk: Any, owner: Any) -> None:
    """While a request holds the organization, as every step of a rotation does, the job leaves its uploads out at once
    and still removes those of another organization; the next pass removes the rest."""
    studio = _studio(desk)
    held, rotation = _held(studio), str(uuid7())
    assert _upload(studio, rotation, [_again(studio, record_id) for record_id in held]).status_code == 200
    # another organization with an upload as old as this one
    other = str(uuid7())
    columns = "kind, version, epoch, header_text, ct, sig, author_key"
    owner.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " SELECT %s, private, %s, created_by, created_at, log_head_seq, log_head_hash FROM hub.org WHERE id = %s",
        (other, str(uuid7()), studio.org),
    )
    owner.execute(
        f"INSERT INTO hub.org_rotation_record (org_id, user_id, rotation_id, credential_id, {columns}, created_at)"
        f" SELECT %s, user_id, rotation_id, credential_id, {columns}, created_at FROM hub.org_rotation_record",
        (other,),
    )
    age = orgowned.UPLOAD_KEPT + timedelta(seconds=1)
    owner.execute("UPDATE hub.org_rotation_record SET created_at = created_at - %s", (age,))
    context = desk.hub.app.state.hub
    with transaction(context.pool) as request:
        lock_owner(request, UUID(studio.org), ORG)
        # the rows a first part removes, held as its request holds them until its end
        request.execute("DELETE FROM hub.org_rotation_record WHERE org_id = %s AND kind = %s", (studio.org, FIRST))
        with storing(context.pool) as waiting:
            waiting.execute("SET LOCAL lock_timeout = '1s'")  # a job that waits fails here
            assert orgowned.prune_uploads(waiting, context.clock()) == 3
    assert {str(row[0]) for row in studio.rows("SELECT org_id FROM hub.org_rotation_record")} == {str(studio.org)}
    assert (jobs.prune_rotations(context), _uploaded(studio)) == (2, 0)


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
    monkeypatch.setattr(verdict, "WARM_PAGE", 2)  # more than one page of either kind of record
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
