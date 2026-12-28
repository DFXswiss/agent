"""The audit rows of a subscription are the same for both agent programs (owner order of 2026-12-27: a subscription of
the one program is treated like one of the other in every part of the platform).

Every write path runs through the real hub once per kind and is held against one list of expected rows, field by field:
action, result, actor, organization, device, target and detail. Only `seq`, `at` and the hashes are left out, and the
IDs of the scene, the kind and its login request are replaced by names (`Stage.rows`), so a row that differs for one
kind fails. No row holds anything of the sealed content.

`OPEN` holds the paths one program does not take like the other yet, each with the pull request or the part of the
order that closes it. Until then each is a strict expected failure that names the exact step, answer and rows of the
hub, so it turns red once anything of them changes: the change that closes it removes its entry from `OPEN` and is held
to the same rows. `UNCONTRACTED` holds the path whose request the contract does not allow for the second program yet, as
strictly. The next attempt of a task after a stored login is missing for the second program as well;
`tests/platform/hub/scheduler/test_model_retry.py` holds that gap.
"""

from __future__ import annotations

import secrets
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import UUID

import pytest
from jsonschema import ValidationError
from psycopg.types.json import Jsonb

from agent_hub.central import renewals
from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.http.writelog import UNAUDITED
from agent_hub.requests import jobs
from tests.platform.hub.central.test_central import central_state, join
from tests.platform.hub.central.test_renewals import HANDOVERS, hand, name, sealed
from tests.platform.hub.conftest import contracts_registry, unaudited_since
from tests.platform.hub.credentials.support import CANARY, Desk, Json
from tests.platform.hub.credentials.test_rotate import _rotate, _wraps
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.requests.test_lifecycle import FIFTEEN_MINUTES
from tests.platform.hub.requests.test_pictures import _picture, _post, _root
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_program_manage import _studio
from tests.platform.hub.subscriptions.test_subscription_address import _sealed as _sealed_address
from tests.platform.hub.subscriptions.test_subscription_address import _sig, _write

FIRST, SECOND = "claude_subscription", "openai_subscription"
LOGIN = {FIRST: "claude.login", SECOND: "program.login"}
"""The kinds of a subscription with the device request that logs each in: the one list of them in this module."""
BODY = {"token": f"{CANARY}-token", "refresh_token": CANARY, "kind": "oauth_login", "email": f"{CANARY}@example.com"}
COLUMNS = (
    "action",
    "result",
    "actor_kind",
    "actor_id",
    "on_behalf_of",
    "agent_id",
    "org_id",
    "wg_id",
    "task_id",
    "session_id",
    "device_id",
    "event_id",
    "target_kind",
    "target_id",
    "detail",
)
"""Every column of `hub.audit` but `seq`, `at` and the hashes."""
BY_ID = "/v1/subscriptions/{id}"
OWN = "/v1/me/credentials/{kind}"
TRANSFERS = "/v1/orgs/{org}/subscription-transfers"
BY_DEVICE = "PUT /v1/device/subscriptions/{id}"
PICTURE = "POST /v1/device/requests/{id}/picture"
HANDED = {"handed": True, "confirmed": False, "outcome": None}
"""The answer to a renewal the hub took over and no executor confirmed yet."""


class Found(NamedTuple):
    """What the hub did at one step of a path: its number, the answer's status and body, and the audit rows."""

    step: int
    status: int
    body: Any
    rows: list[Json]


class Unlike(AssertionError):
    """A step of a path that is not the expected one, with what the hub did instead."""

    def __init__(self, found: Found, expected: str) -> None:
        super().__init__(f"expected {expected}; found {found}")
        self.found = found


@dataclass
class Stage:
    """The scene of one path for one kind, and the audit rows written since the last look at them."""

    studio: Studio
    kind: str
    record: str = field(default_factory=lambda: str(uuid7()))
    names: dict[str, str] = field(default_factory=dict)
    seen: int = 0
    steps: int = 0

    @classmethod
    def of(cls, desk: Desk, kind: str) -> Stage:
        studio = _studio(desk)
        scene = studio.scene
        stage = cls(studio, kind)
        stage.names = {
            kind: "<kind>",
            LOGIN[kind]: "<login>",
            stage.record: "<record>",
            studio.org: "<org>",
            scene.admin.id: "<admin>",
            scene.writer.id: "<writer>",
            scene.reader.id: "<reader>",
            scene.device.id: "<device>",
            scene.other_device.id: "<other_device>",
        }
        stage.rows()
        return stage

    @property
    def desk(self) -> Desk:
        return self.studio.desk

    def named(self, value: Any) -> Any:
        """An ID, the kind or its login request by its name in this scene; any other value as it is."""
        return value if value is None or isinstance(value, int) else self.names.get(str(value), str(value))

    def rows(self) -> list[Json]:
        """The rows since the last call, without the reads and without the columns that are empty."""
        found = self.studio.rows(
            f"SELECT seq, {', '.join(COLUMNS)} FROM hub.audit WHERE seq > %s AND action NOT LIKE 'read.%%'"
            " ORDER BY seq",
            self.seen,
        )
        if found:
            self.seen = int(found[-1][0])
        assert CANARY not in str(found)
        rows = []
        for _seq, *values in found:
            row = {column: value for column, value in zip(COLUMNS, values, strict=True) if value is not None}
            detail = {key: self.named(value) for key, value in row.pop("detail").items()}
            rows.append({**{column: self.named(value) for column, value in row.items()}, "detail": detail})
        return rows

    def check(self, answer: Any, *expected: Json, status: int = 200, body: Json | None = None) -> None:
        """One step of the path: the answer's status, its whole body when one is named, and exactly the expected rows
        since the last look."""
        self.steps += 1
        found = Found(self.steps, answer.status_code, answer.json() if answer.content else None, self.rows())
        same = (found.status, found.rows) == (status, list(expected)) and (body is None or found.body == body)
        if not same:
            raise Unlike(found, f"status {status}, body {body or 'of any form'}, rows {list(expected)}")

    def ours(self, author: Actor, version: int = 1, epoch: int = 1, **body: Any) -> Json:
        """The organization's record as `version`, sealed under its key."""
        return self.desk.record(
            self.studio.org_actor,
            self.kind,
            record_id=self.record,
            version=version,
            epoch=epoch,
            author=author,
            key=self.studio.org_key(epoch),
            body={**BODY, **body},
        )

    def own(self, owner: Actor, version: int = 1, author: Actor | None = None, **body: Any) -> Json:
        """A person's record as `version`, sealed under the person's `CK`."""
        return self.desk.record(
            owner, self.kind, record_id=self.record, version=version, author=author, body={**BODY, **body}
        )

    def put(self, person: Actor, record: Json, expected: int, **extra: Any) -> Any:
        body = {"record": record, "expected_version": expected, **extra}
        return person.browser.put(f"/v1/subscriptions/{self.record}", json=body)

    def device_put(self, device: Actor, owner: str, record: Json, expected: int, **extra: Any) -> Any:
        body = {"owner_id": owner, "record": record, "expected_version": expected, **extra}
        return self.desk.client(device).put(f"/v1/device/subscriptions/{self.record}", json=body)

    def hold(self, person: Actor) -> Json:
        """The person's stored subscription, created by the form without an ID as a login of either program is."""
        record = self.own(person)
        self.check(self.desk.put(person, record, 0), _put(1, person=self.named(person.id)))
        return record

    def ask(self, title: str) -> tuple[str, Any]:
        """The admin's login request for the organization's record, known as `title`, and its answer."""
        body = {"kind": self.kind, "owner": self.studio.org, "subscription_id": self.record}
        scene = self.studio.scene
        envelope = self.desk.request(scene.admin, scene.device, LOGIN[self.kind], body=body)
        request_id = str(envelope["header"]["id"])
        self.names[request_id] = title
        sent = {"envelope": envelope, "org_id": self.studio.org, "slot": self.record}
        return request_id, scene.admin.browser.post("/v1/device-requests", json=sent)

    def move(self, title: str, direction: str) -> tuple[str, Any]:
        """The admin's start of a transfer job of the record, known as `title`; its ID and the answer."""
        job = str(uuid7())
        self.names[job] = title
        return job, self.start(job, direction)

    def start(self, job: str, direction: str) -> Any:
        body = {"id": job, "direction": direction, "filter": "all", "subscriptions": [self.record]}
        return self.studio.scene.admin.browser.post(f"/v1/orgs/{self.studio.org}/subscription-transfers", json=body)

    def item(self, job: str, **body: Any) -> Any:
        url = f"/v1/orgs/{self.studio.org}/subscription-transfers/{job}/items/{self.record}"
        return self.studio.scene.admin.browser.put(url, json=body)


# --- the expected rows ---------------------------------------------------------------------------------------------


def _by(actor: str, action: str, *, result: str = "ok", **rest: Any) -> Json:
    """A row of `actor`; one of a device names the device as well, one of the hub's own jobs (`<hub>`) no actor."""
    if actor == "<hub>":
        return {"action": action, "result": result, "actor_kind": "hub", **rest}
    device = actor in ("<device>", "<other_device>")
    found: Json = {"action": action, "result": result, "actor_kind": "device" if device else "user", "actor_id": actor}
    return {**found, **({"device_id": actor} if device else {}), **rest}


def _record(action: str, version: int, *, actor: str, org: bool) -> Json:
    detail = {"kind": "<kind>", "version": version, "owner_kind": "org" if org else "user"}
    owner = {"org_id": "<org>"} if org else {}
    return _by(actor, action, **owner, target_kind="credential", target_id="<record>", detail=detail)


def _put(version: int, *, actor: str = "<admin>", person: str | None = None) -> Json:
    """`credential.put` of the organization's record by `actor`, or of the record of `person`, by the person unless
    `actor` is a device."""
    by = person if person is not None and actor == "<admin>" else actor
    return _record("credential.put", version, actor=by, org=person is None)


def _delete(version: int, *, person: str | None = None) -> Json:
    return _record("credential.delete", version, actor=person or "<admin>", org=person is None)


def _guard(
    actor: str, request: str, target: tuple[str, str] | None = None, *, refused: tuple[int, str, str] | None = None
) -> Json:
    """The pipeline's own row of `request` (method and route): an unchanged repeat or a route without a row of its own
    (`request.write`), or a refusal `(status, code, result)`; a route without a parameter names no target."""
    method, route = request.split(" ")
    status, code, result = refused or (200, "ok", "ok")
    org = {"org_id": "<org>"} if "{org}" in route else {}
    named = {} if target is None else {"target_kind": target[0], "target_id": target[1]}
    return _by(
        actor,
        "request.refused" if refused else "request.write",
        result=result,
        **org,
        **named,
        detail={"method": method, "route": route, "status": status, "code": code},
    )


def _asked(state: str, actor: str = "<admin>", request: str = "<request>", *, kind: str = "<login>") -> Json:
    row = _by(
        actor,
        f"device_request.{state}",
        target_kind="device_request",
        target_id=request,
        detail={"kind": kind, "error_code": None},
    )
    return {**row, "device_id": "<device>"}


def _transfer(action: str, job: str, **detail: Any) -> Json:
    return _by(
        "<admin>",
        f"subscription.{action}",
        org_id="<org>",
        target_kind="subscription_transfer",
        target_id=job,
        detail={"transfer_id": job, **detail},
    )


STALE = (409, "version_conflict", "rejected")
GONE = (404, "not_found", "denied")
FORBIDDEN = (403, "forbidden", "denied")
RECORD = ("id", "<record>")


# --- the paths both kinds have -------------------------------------------------------------------------------------


def organization_record(stage: Stage) -> None:
    """Store, repeat, a new name and note, a stale write, the logout, the address, the removal and its repeat; a
    member that is no admin is refused."""
    studio = stage.studio
    admin, reader = studio.scene.admin, studio.scene.reader
    first = stage.ours(admin)
    refused = stage.put(reader, stage.ours(reader), 0, org_id=studio.org)
    stage.check(refused, _guard("<reader>", f"PUT {BY_ID}", RECORD, refused=FORBIDDEN), status=403)
    stage.check(stage.put(admin, first, 0, org_id=studio.org), _put(1))
    stage.check(stage.put(admin, first, 0, org_id=studio.org), _guard("<admin>", f"PUT {BY_ID}", RECORD))
    stage.check(stage.put(admin, stage.ours(admin, 2, name="Seat", note="for reviews"), 1), _put(2))
    stale = stage.put(admin, stage.ours(admin, 2, name="Other"), 1)
    stage.check(stale, _guard("<admin>", f"PUT {BY_ID}", RECORD, refused=STALE), status=409)
    stage.check(stage.put(admin, stage.ours(admin, 3, relogin="logged_out"), 2), _put(3))
    address = _sealed_address(studio, stage.record)
    written = _write(admin, stage.record, address, version=3, sig=_sig(studio, stage.record))
    stage.check(written, _guard("<admin>", f"PUT {BY_ID}/addresses", RECORD))
    foreign = reader.browser.delete(f"/v1/subscriptions/{stage.record}")
    stage.check(foreign, _guard("<reader>", f"DELETE {BY_ID}", RECORD, refused=GONE), status=404)
    stage.check(admin.browser.delete(f"/v1/subscriptions/{stage.record}"), _delete(3))
    again = admin.browser.delete(f"/v1/subscriptions/{stage.record}")
    stage.check(again, _guard("<admin>", f"DELETE {BY_ID}", RECORD, refused=GONE), status=404)


def organization_login(stage: Stage) -> None:
    """An admin's login request, the one that replaces it, its delivery, the device's write and its last answer."""
    device, admin = stage.studio.scene.device, stage.studio.scene.admin
    client = stage.desk.client(device)
    _request_id, sent = stage.ask("<replaced>")
    stage.check(sent, _asked("pending", request="<replaced>"))
    request_id, sent = stage.ask("<request>")
    stage.check(sent, _asked("failed", request="<replaced>"), _asked("pending"))
    stage.check(client.get(f"/v1/device/requests/{request_id}"), _asked("delivered", "<device>"))
    stored = stage.device_put(device, stage.studio.org, stage.ours(device), 0, request_id=request_id)
    stage.check(stored, _put(1, actor="<device>"))
    envelope = stage.desk.response(device, admin, request_id, LOGIN[stage.kind], final=True)
    answered = client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": envelope})
    stage.check(answered, _asked("answered", "<device>"))


def removal_during_login(stage: Stage) -> None:
    """An admin removes the record while a login of it is open: the device's write of that login is refused, it never
    brings the record back (ADR-1882, "Built: the records are managed by ID" point 4)."""
    device, admin, org = stage.studio.scene.device, stage.studio.scene.admin, stage.studio.org
    stage.check(stage.put(admin, stage.ours(admin), 0, org_id=org), _put(1))
    request_id, sent = stage.ask("<request>")
    stage.check(sent, _asked("pending"))
    stage.check(stage.desk.client(device).get(f"/v1/device/requests/{request_id}"), _asked("delivered", "<device>"))
    stage.check(admin.browser.delete(f"/v1/subscriptions/{stage.record}"), _delete(1))
    late = stage.device_put(device, org, stage.ours(device), 0, request_id=request_id)
    refused = _guard("<device>", BY_DEVICE, RECORD, refused=FORBIDDEN)
    stage.check(late, refused, status=403, body={"error": "forbidden"})


def login_expiry(stage: Stage) -> None:
    """A login request nobody answers in 15 minutes is closed by the hub's job; a late write of it is refused."""
    device = stage.studio.scene.device
    request_id, sent = stage.ask("<request>")
    stage.check(sent, _asked("pending"))
    stage.check(stage.desk.client(device).get(f"/v1/device/requests/{request_id}"), _asked("delivered", "<device>"))
    stage.desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert jobs.expire(stage.desk.hub.app.state.hub) == 1
    assert stage.rows() == [_asked("expired", "<hub>")]
    late = stage.device_put(device, stage.studio.org, stage.ours(device), 0, request_id=request_id)
    stage.check(late, _guard("<device>", BY_DEVICE, RECORD, refused=FORBIDDEN), status=403)


def credential_check(stage: Stage) -> None:
    """The request that checks a stored credential: sent, delivered and answered. The hub sees only its sealed body, so
    the kind in it never reaches a row, and the hub cannot refuse a body its contract does not allow. The path holds
    the body against the contract itself, before it sends anything (`UNCONTRACTED`)."""
    desk, scene = stage.desk, stage.studio.scene
    check, client, body = "credential.check", desk.client(scene.device), {"kind": stage.kind}
    contracts_registry().validate(f"requests/{check}.request.json", body)
    envelope = desk.request(scene.writer, scene.device, check, body=body)
    request_id = str(envelope["header"]["id"])
    stage.names[request_id] = "<request>"
    stage.check(desk.send(scene.writer, envelope), _asked("pending", "<writer>", kind=check))
    delivered = client.get(f"/v1/device/requests/{request_id}")
    stage.check(delivered, _asked("delivered", "<device>", kind=check))
    final = desk.response(scene.device, scene.writer, request_id, check, final=True)
    answered = client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": final})
    stage.check(answered, _asked("answered", "<device>", kind=check))


def organization_renewal(stage: Stage) -> None:
    """The elected device renews the record without a request; another holder of the key is refused."""
    studio = stage.studio
    device, other = studio.scene.device, studio.scene.other_device
    stage.check(stage.put(studio.scene.admin, stage.ours(studio.scene.admin), 0, org_id=studio.org), _put(1))
    _online(studio, device)
    refused = stage.device_put(other, studio.org, stage.ours(other, 2), 1)
    stage.check(refused, _guard("<other_device>", BY_DEVICE, RECORD, refused=FORBIDDEN), status=403)
    stage.check(stage.device_put(device, studio.org, stage.ours(device, 2), 1), _put(2, actor="<device>"))


def organization_rotation(stage: Stage) -> None:
    """The rotation of the organization's credential key seals the record again."""
    studio = stage.studio
    scene = studio.scene
    stage.check(stage.put(scene.admin, stage.ours(scene.admin), 0, org_id=studio.org), _put(1))
    readers = [scene.device, scene.other_device, scene.admin]
    rotated = _key_epoch(studio, 2, readers, [stage.ours(scene.admin, 2, epoch=2)])
    expected = _by(
        "<admin>",
        "credential.rotate",
        org_id="<org>",
        target_kind="credential_key",
        target_id="<org>",
        detail={"epoch": 2, "records": 1, "owner_kind": "org"},
    )
    stage.check(rotated, expected)


def transfer(stage: Stage) -> None:
    """A person's subscription moves to the organization and back; a job that is started again after its reservation
    releases the item of the older one, and an item the client cannot move ends failed."""
    admin = stage.studio.scene.admin
    stage.hold(admin)
    jobs, items = f"POST {TRANSFERS}", f"PUT {TRANSFERS}/{{id}}/items/{{subscription}}"
    job, started = stage.move("<job>", "to_org")
    stage.check(started, _transfer("transfer_start", "<job>", direction="to_org", items=1))
    stage.check(stage.start(job, "to_org"), _guard("<admin>", jobs, ("org", "<org>")))
    moved = {"record": stage.ours(admin, 2), "expected_version": 1}
    owners = {"from_owner": "<admin>", "to_owner": "<org>"}
    done = _transfer("transfer_item", "<job>", subscription_id="<record>", **owners, version=2)
    stage.check(stage.item(job, **moved), done)
    stage.check(stage.item(job, **moved), _guard("<admin>", items, ("subscription", "<record>")))
    back, started = stage.move("<back>", "to_user")
    stage.check(started, _transfer("transfer_start", "<back>", direction="to_user", items=1))
    owners = {"from_owner": "<org>", "to_owner": "<admin>"}
    done = _transfer("transfer_item", "<back>", subscription_id="<record>", **owners, version=3)
    stage.check(stage.item(back, record=stage.own(admin, 3), expected_version=2), done)
    _left, started = stage.move("<left>", "to_org")
    stage.check(started, _transfer("transfer_start", "<left>", direction="to_org", items=1))
    stage.studio.execute(
        "UPDATE hub.subscription_transfer_item SET updated_at = updated_at - interval '1 day' WHERE state = 'pending'"
    )
    last, started = stage.move("<last>", "to_org")
    released = _transfer("transfer_item", "<left>", subscription_id="<record>", failed="released")
    stage.check(started, released, _transfer("transfer_start", "<last>", direction="to_org", items=1))
    failed = _transfer("transfer_item", "<last>", subscription_id="<record>", failed="unreadable")
    stage.check(stage.item(last, failed="unreadable"), failed)


def person_record(stage: Stage) -> None:
    """A person's record by its kind: store, repeat, change, a stale write, the removal and its repeat."""
    desk, writer = stage.desk, stage.studio.scene.writer
    target = ("kind", "<kind>")
    first = stage.own(writer)
    stage.check(desk.put(writer, first, 0), _put(1, person="<writer>"))
    stage.check(desk.put(writer, first, 0), _guard("<writer>", f"PUT {OWN}", target))
    stage.check(desk.put(writer, stage.own(writer, 2, name="Seat"), 1), _put(2, person="<writer>"))
    stale = desk.put(writer, stage.own(writer, 2, name="Other"), 1)
    stage.check(stale, _guard("<writer>", f"PUT {OWN}", target, refused=STALE), status=409)
    url = f"/v1/me/credentials/{stage.kind}"
    stage.check(writer.browser.delete(url), _delete(2, person="<writer>"))
    again = _guard("<writer>", f"DELETE {OWN}", target, refused=GONE)
    stage.check(writer.browser.delete(url), again, status=404)


def person_login(stage: Stage) -> None:
    """A person's login request and the device's write of its result."""
    desk, scene = stage.desk, stage.studio.scene
    login = LOGIN[stage.kind]
    envelope = desk.request(scene.writer, scene.device, login, body={"kind": stage.kind})
    request_id = str(envelope["header"]["id"])
    stage.names[request_id] = "<request>"
    stage.check(desk.send(scene.writer, envelope), _asked("pending", "<writer>"))
    body = {"record": stage.own(scene.writer, author=scene.device), "expected_version": 0, "request_id": request_id}
    stored = desk.client(scene.device).put(f"/v1/device/credentials/{scene.writer.id}/{stage.kind}", json=body)
    stage.check(stored, _put(1, actor="<device>", person="<writer>"))


def person_renewal(stage: Stage) -> None:
    """The elected device renews a person's subscription by its ID without a request."""
    scene = stage.studio.scene
    device, writer = scene.device, scene.writer
    stage.hold(writer)
    _online(stage.studio, device)
    record = stage.own(writer, 2, author=device)
    stage.check(stage.device_put(device, writer.id, record, 1), _put(2, actor="<device>", person="<writer>"))


def person_record_managed_by_id(stage: Stage) -> None:
    """A person's stored subscription, whichever form created it, is changed and removed by its ID
    (`agent_hub.subscriptions.routes`); a stale write, another person and a repeat of the removal are refused."""
    writer, reader = stage.studio.scene.writer, stage.studio.scene.reader
    stage.hold(writer)
    stage.check(stage.put(writer, stage.own(writer, 2, name="Seat"), 1), _put(2, person="<writer>"))
    stale = stage.put(writer, stage.own(writer, 2, name="Other"), 1)
    stage.check(stale, _guard("<writer>", f"PUT {BY_ID}", RECORD, refused=STALE), status=409)
    url = f"/v1/subscriptions/{stage.record}"
    refused = _guard("<reader>", f"DELETE {BY_ID}", RECORD, refused=GONE)
    stage.check(reader.browser.delete(url), refused, status=404)
    stage.check(writer.browser.delete(url), _delete(2, person="<writer>"))
    gone = _guard("<writer>", f"DELETE {BY_ID}", RECORD, refused=GONE)
    stage.check(writer.browser.delete(url), gone, status=404)


def person_rotation(stage: Stage) -> None:
    """The rotation of a person's credential key seals the record again."""
    desk, writer = stage.desk, stage.studio.scene.writer
    stage.check(desk.put(writer, stage.own(writer), 0), _put(1, person="<writer>"))
    key = desk.key_only(writer, 2)
    record = desk.record(writer, stage.kind, record_id=stage.record, version=2, epoch=2, key=key, body=BODY)
    expected = _by(
        "<writer>",
        "credential.rotate",
        target_kind="credential_key",
        target_id="<writer>",
        detail={"epoch": 2, "records": 1},
    )
    stage.check(_rotate(writer, 2, _wraps(desk, writer), [record]), expected)


# --- the paths the second program does not have yet (part B) -------------------------------------------------------


def person_record_by_id(stage: Stage) -> None:
    """A person's new subscription by its ID (`agent_hub.subscriptions.routes._write_owner`)."""
    writer = stage.studio.scene.writer
    stage.check(stage.put(writer, stage.own(writer), 0), _put(1, person="<writer>"))
    removed = writer.browser.delete(f"/v1/subscriptions/{stage.record}")
    stage.check(removed, _delete(1, person="<writer>"))


def use_and_release(stage: Stage) -> None:
    """A person lends a subscription to the organization with a write and takes it back
    (`agent_hub.subscriptions.routes.put_subscription`, `use`): the record's own row, and for the same version with
    another use the pipeline's row."""
    writer, org = stage.studio.scene.writer, stage.studio.org
    record = stage.own(writer)
    stage.check(stage.put(writer, record, 0, use={"pool": False, "orgs": [org]}), _put(1, person="<writer>"))
    released = stage.put(writer, record, 0, use={"pool": False, "orgs": []})
    stage.check(released, _guard("<writer>", f"PUT {BY_ID}", RECORD))


def duplicate_account(stage: Stage) -> None:
    """The upload of an account that is a subscription of the organization already is refused
    (`agent_hub.credentials.routes.put_credential`, `account_ref`)."""
    studio, scene, ref = stage.studio, stage.studio.scene, "a" * 64
    held, now = str(uuid7()), studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        *(held, scene.admin.id, stage.kind, secrets.token_bytes(32), secrets.token_bytes(64), now, now),
        stage.kind == SECOND,
    )
    studio.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        *(held, scene.admin.id, Jsonb([studio.org]), now),
    )
    studio.execute(
        "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
        " VALUES (%s, %s, %s, %s, 'measured')",
        *(held, scene.admin.id, ref, now),
    )
    body = {"record": stage.own(scene.writer), "expected_version": 0, "account_ref": ref}
    answer = scene.writer.browser.put(f"/v1/me/credentials/{stage.kind}", json=body)
    refused = (409, "subscription_duplicate_account", "rejected")
    stage.check(answer, _guard("<writer>", f"PUT {OWN}", ("kind", "<kind>"), refused=refused), status=409)


def login_picture(stage: Stage) -> None:
    """The picture of a check for humans during a login (`agent_hub.requests.store.PICTURE_KINDS`)."""
    desk, login = stage.desk, LOGIN[stage.kind]
    root = _root(desk, login)
    stage.names[root] = "<request>"
    stage.rows()
    answer = _post(desk.client(stage.studio.scene.device), root, _picture(desk, root, kind=login))
    stage.check(answer, _guard("<device>", PICTURE, ("id", "<request>")))


def renewal_hand_over(stage: Stage) -> None:
    """A runner device hands a pending renewal to the central executor, which confirms it
    (`agent_hub.central.renewals.hand_over`, `KIND`)."""
    desk = stage.desk
    first, second = desk.fleet.platform_device()[0], desk.fleet.platform_device()[0]
    runner, executor = sorted((first, second), key=lambda actor: actor.id)
    for device in (runner, executor):
        join(desk, device)
    name(desk, executor)
    # the names of the two devices `_by` knows as devices
    stage.names.update({runner.id: "<device>", executor.id: "<other_device>"})
    stage.rows()
    record = stage.hold(stage.studio.scene.writer)
    handed = hand(desk, runner, record, [sealed(desk, runner, executor, record)])
    put = {"subscription": "<record>", "base_version": 1, "executors": 1}
    stage.check(handed, _by("<device>", "renewal_handover.put", detail=put), body=HANDED)
    [waiting] = central_state(desk, executor)["renewals"]
    body = {"handover_id": waiting["handover_id"], "outcome": "written"}
    confirmed = desk.client(executor).post(f"{HANDOVERS}/confirm", json=body)
    end = {"subscription": "<record>", "base_version": 1, "sender": "<device>", "outcome": "written"}
    stage.check(confirmed, _by("<other_device>", "renewal_handover.confirm", detail=end))


Path = Callable[[Stage], None]
SHARED: tuple[Path, ...] = (
    organization_record,
    organization_login,
    organization_renewal,
    organization_rotation,
    removal_during_login,
    login_expiry,
    credential_check,
    transfer,
    person_record,
    person_login,
    person_renewal,
    person_record_managed_by_id,
    person_rotation,
)
PART_B: tuple[Path, ...] = (
    person_record_by_id,
    use_and_release,
    duplicate_account,
    login_picture,
    renewal_hand_over,
)


class Gap(NamedTuple):
    """A path one program does not take like the other yet: the pull request that closes it, and exactly what the hub
    does at the step it stops at."""

    closes: str
    found: Found


def _refused(request: str, target: tuple[str, str], actor: str, body: Json, refused: tuple[int, str, str]) -> Found:
    """The hub refuses the first step of a path with `body` and leaves the pipeline's row alone."""
    return Found(1, refused[0], body, [_guard(actor, request, target, refused=refused)])


def _pointing(pointer: str) -> Json:
    return {"error": "request_invalid", "detail": {"pointers": [pointer]}}


INVALID = (400, "request_invalid", "rejected")
HAND_OVER = f"POST {HANDOVERS}"
OPEN: dict[tuple[Path, str], Gap] = {
    (removal_during_login, FIRST): Gap(
        "#3378",
        Found(5, 200, {"version": 1}, [_put(1, actor="<device>")]),
    ),
    (person_record_by_id, SECOND): Gap(
        "#3378",
        _refused(f"PUT {BY_ID}", RECORD, "<writer>", _pointing("/org_id"), INVALID),
    ),
    (use_and_release, SECOND): Gap(
        "#3378",
        _refused(f"PUT {BY_ID}", RECORD, "<writer>", _pointing("/use"), INVALID),
    ),
    (duplicate_account, SECOND): Gap(
        "part B",
        _refused(
            f"PUT {OWN}",
            ("kind", "<kind>"),
            "<writer>",
            {"error": "params_invalid"},
            (400, "params_invalid", "rejected"),
        ),
    ),
    (login_picture, SECOND): Gap(
        "part B",
        _refused(PICTURE, ("id", "<request>"), "<device>", {"error": "forbidden"}, FORBIDDEN),
    ),
    (renewal_hand_over, SECOND): Gap(
        "part B",
        Found(2, 200, {"handed": False, "confirmed": False, "outcome": None}, [_guard("<device>", HAND_OVER)]),
    ),
}
"""The paths one program does not take like the other yet, each with the step it stops at and the hub's exact answer
and audit rows there. The first program stores a record again that an admin removed while a login of it was open; the
second one is refused, which is right for both: a login never brings back what an admin removed (ADR-1882, "Built: the
records are managed by ID" point 4). For the second program a person's new record needs an organization, `use` and
`account_ref` are the first program's, a login relays no picture, and a renewal is not handed over (an unchanged
request, `handed` false)."""
UNCONTRACTED: dict[tuple[Path, str], str] = {(credential_check, SECOND): "#3378"}
"""The paths whose sealed body the contract does not allow for one program yet, each with the pull request that closes
it: the hub cannot read such a body, so the gap is in the contract and not in an answer of the hub."""


def _paths() -> Iterator[Any]:
    for path in (*SHARED, *PART_B):
        for kind in LOGIN:
            if (path, kind) not in OPEN and (path, kind) not in UNCONTRACTED:
                yield pytest.param(path, kind, id=f"{path.__name__}-{kind}")


@pytest.mark.parametrize(("path", "kind"), list(_paths()))
def test_a_write_path_leaves_the_same_audit_rows_for_both_programs(desk: Desk, path: Path, kind: str) -> None:
    path(Stage.of(desk, kind))


def _alike(path: Path, stage: Stage, closes: str) -> None:
    """Fails with what to do once both programs take `path` alike."""
    path(stage)
    pytest.fail(f"{closes}: both programs take this path alike now, remove the entry of {path.__name__}")


@pytest.mark.parametrize(("path", "kind"), [pytest.param(*key, id=f"{key[0].__name__}-{key[1]}") for key in OPEN])
def test_an_open_path_stops_exactly_where_its_pull_request_closes_it(desk: Desk, path: Path, kind: str) -> None:
    """The strict expected failure of a path of `OPEN`: the step, the status, the whole answer and every audit row. It
    is no `xfail`: pytest reports one as skipped, and `scripts/last_test_results.py` enters no result of a run with a
    skipped test."""
    gap, stage = OPEN[path, kind], Stage.of(desk, kind)
    with pytest.raises(Unlike) as stopped:
        _alike(path, stage, gap.closes)
    assert stopped.value.found == gap.found


def test_the_contract_of_a_credential_check_does_not_allow_the_second_program_yet(desk: Desk) -> None:
    """The strict expected failure of the path of `UNCONTRACTED`: the contract refuses the kind and nothing else of the
    body, and nothing was sent. Once #3378 allows the kind, the path runs through the hub and this test turns red."""
    stage = Stage.of(desk, SECOND)
    with pytest.raises(ValidationError) as refused:
        _alike(credential_check, stage, UNCONTRACTED[credential_check, SECOND])
    found = refused.value
    assert (list(found.path), found.validator, found.instance) == (["kind"], "enum", SECOND)
    assert (stage.steps, stage.rows()) == (0, [])


@pytest.mark.parametrize("event", [True, False], ids=["with_its_event", "without_its_event"])
def test_a_hand_over_without_its_event_is_not_taken_for_the_open_path(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, event: bool
) -> None:
    """The proof of the strict failure of `renewal_hand_over`: a hub that hands a renewal of the second program over
    passes the path with the event, and without it is neither the path nor its entry in `OPEN`. The record of the
    program is found by its ID, as part B makes it."""

    def either(connection: Any, record_id: UUID, _kind: str) -> records.Identity | None:
        return records.load_identity(connection, record_id, SECOND)

    stage = Stage.of(desk, SECOND)
    monkeypatch.setattr(renewals, "records", SimpleNamespace(load_identity=either, device_key=records.device_key))
    if event:
        renewal_hand_over(stage)
        return
    monkeypatch.setattr(renewals, "_audit", lambda *_args, **_detail: None)
    before = Counter(UNAUDITED)
    with pytest.raises(Unlike) as stopped:
        renewal_hand_over(stage)
    # the answer alone tells it from the entry in `OPEN`: the pipeline's row is the same for an unchanged request
    assert stopped.value.found == Found(2, 200, HANDED, [_guard("<device>", HAND_OVER)])
    assert stopped.value.found != OPEN[renewal_hand_over, SECOND].found
    lost = unaudited_since(before)
    UNAUDITED.subtract(lost)  # made on purpose here: the suite fails every other test that leaves such a write
    assert lost == {HAND_OVER: 1}


@pytest.mark.parametrize("kind", list(LOGIN))
def test_the_audit_list_shows_the_rows_of_both_programs_alike(desk: Desk, kind: str) -> None:
    """`GET /v1/orgs/{org}/audit`, which the web client and the tool `list_audit` read: the filter by action finds the
    row of either kind, with the same fields."""
    stage = Stage.of(desk, kind)
    admin, org = stage.studio.scene.admin, stage.studio.org
    stage.check(stage.put(admin, stage.ours(admin), 0, org_id=org), _put(1))
    answer = admin.browser.get(f"/v1/orgs/{org}/audit", params={"action": "credential.put", "limit": "200"})
    assert answer.status_code == 200, answer.text
    [row] = answer.json()["rows"]
    fields = ("action", "result", "actor_id", "org_id", "target_kind", "target_id")
    shown = {key: stage.named(row[key]) for key in fields}
    expected = _put(1)
    assert shown == {key: expected[key] for key in shown}
    assert {key: stage.named(value) for key, value in row["detail"].items()} == expected["detail"]
