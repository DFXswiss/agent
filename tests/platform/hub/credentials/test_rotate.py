"""U-HUB-credentials (R-4.2, R-5.4): the CK rotation `POST /v1/me/credentials/rotate` (03-api.md section 4.8,
04-crypto.md section 5.10): new epoch, wraps and every record re-encrypted in one transaction - a refusal of any part
changes nothing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records, routes
from agent_hub.crypto.encoding import b64u_decode, canonical
from agent_hub.models import candidate_rows
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.kind_cases import each_kind

NO_CONTRACT = {"contract": False}
ROOT = Path(__file__).resolve().parents[4]
BOT_ID = 123456789
"""The numeric ID of a made-up bot (the number before the colon of its token; no token appears here)."""


def _stored_before(desk: Desk, owner: Actor, record: Json) -> None:
    """`record`, a user's `kas` record of version 1, written as a hub from before the switch `org_kas` stored it."""
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary) VALUES (%s, %s, 'kas', 1, 1, %s, %s, %s, %s, 'user', %s, true)",
            (
                record["header"]["id"],
                owner.id,
                canonical(record["header"]).decode("ascii"),
                b64u_decode(record["ct"]),
                b64u_decode(record["sig"]),
                now,
                now,
            ),
        )


def _setup(desk: Desk) -> tuple[Actor, dict[str, Json]]:
    """The writer with a github (v1) and a mailbox record (v2)."""
    writer = desk.scene.writer
    github = desk.record(writer, "github")
    assert desk.put(writer, github, 0).status_code == 200
    mailbox = desk.record(writer, "mailbox")
    assert desk.put(writer, mailbox, 0).status_code == 200
    mailbox2 = desk.record(writer, "mailbox", version=2, record_id=mailbox["header"]["id"])
    assert desk.put(writer, mailbox2, 1).status_code == 200
    return writer, {"github": github, "mailbox": mailbox2}


def _rotated(desk: Desk, writer: Actor, stored: dict[str, Json], epoch: int = 2) -> list[Json]:
    return [
        desk.record(
            writer,
            kind,
            version=record["header"]["version"] + 1,
            epoch=epoch,
            record_id=record["header"]["id"],
            key=desk.key_only(writer, epoch),
        )
        for kind, record in sorted(stored.items())
    ]


def _wraps(desk: Desk, writer: Actor, epoch: int = 2) -> list[Json]:
    recipients = [writer, desk.scene.device, desk.scene.other_device]
    return [desk.wrap(writer, writer, epoch, recipient) for recipient in recipients]


def _rotate(writer: Actor, epoch: int, wraps: list[Json], records: list[Json], **options: Any) -> Any:
    return writer.browser.post(
        "/v1/me/credentials/rotate", json={"epoch": epoch, "wraps": wraps, "records": records}, **options
    )


def _snapshot(desk: Desk, writer: Actor) -> tuple[Any, ...]:
    return (
        desk.world.rows("SELECT epoch FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", writer.id),
        desk.world.rows("SELECT recipient_id, epoch FROM hub.key_wrap WHERE scope_id = %s ORDER BY 1, 2", writer.id),
        desk.world.rows(
            "SELECT kind, version, epoch, header_text, ct, sig FROM hub.credential WHERE owner_id = %s ORDER BY kind",
            writer.id,
        ),
        desk.audit("credential.rotate"),
    )


def test_rotation_replaces_epoch_wraps_and_records(desk: Desk, published: MemoryPublisher) -> None:
    writer, stored = _setup(desk)
    published.clear()
    records = _rotated(desk, writer, stored)
    response = _rotate(writer, 2, _wraps(desk, writer), records)
    assert response.status_code == 200, response.text
    assert response.json() == {}
    epochs = desk.world.rows("SELECT epoch FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", writer.id)
    assert sorted(epochs) == [(1,), (2,)]
    wraps = desk.world.rows(
        "SELECT recipient_id::text, wrapped_by::text FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s"
        " AND epoch = 2 ORDER BY recipient_id",
        writer.id,
    )
    recipients = sorted([writer.id, desk.scene.device.id, desk.scene.other_device.id])
    assert wraps == [(recipient, writer.id) for recipient in recipients]
    for record in records:
        kind = record["header"]["kind"]
        assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": record}
    listed = writer.browser.get("/v1/me/credentials").json()["credentials"]
    assert sorted((item["kind"], item["version"], item["epoch"]) for item in listed) == [
        ("github", 2, 2),
        ("mailbox", 3, 2),
    ]
    [(actor_kind, actor_id, _device, target_kind, target_id, detail)] = desk.audit("credential.rotate")
    assert (actor_kind, str(actor_id), target_kind, target_id) == ("user", writer.id, "credential_key", writer.id)
    assert detail == {"epoch": 2, "records": 2}
    frames = sorted((item.frame, item.audience.kind, str(item.audience.id)) for item in published.items())
    devices = sorted([desk.scene.device.id, desk.scene.other_device.id])
    assert frames == sorted(
        [("credentials", "device", device) for device in devices]
        + [("wraps", "device", device) for device in devices]
        + [("wraps", "user", writer.id)]
    )
    later = desk.record(writer, "github", version=2, record_id=stored["github"]["header"]["id"])
    assert desk.put(writer, later, 1).json() == {"error": "epoch_stale"}


@each_kind()
@pytest.mark.parametrize("same_id", [True, False], ids=["same-id", "another-id"])
def test_a_login_stored_again_is_not_replaced(desk: Desk, subscription_kind: str, same_id: bool) -> None:
    """A login deleted and stored again has the same version, and may have the same ID: a rotation that names the
    signature it opened is refused as a whole, one that names the stored signature passes."""
    writer = desk.scene.writer
    opened = desk.record(writer, subscription_kind)
    assert desk.put(writer, opened, 0).status_code == 200
    assert writer.browser.delete(f"/v1/me/credentials/{subscription_kind}").status_code == 200
    again = desk.record(writer, subscription_kind, record_id=opened["header"]["id"] if same_id else None)
    assert desk.put(writer, again, 0).status_code == 200
    assert (again["header"]["id"] == opened["header"]["id"], again["header"]["version"]) == (same_id, 1)
    assert again["sig"] != opened["sig"]
    path, before = "/v1/me/credentials/rotate", _snapshot(desk, writer)

    def named(record: Json) -> Json:
        rotated = _rotated(desk, writer, {subscription_kind: record})
        replaced = [{"id": record["header"]["id"], "sig": record["sig"]}]
        return {"epoch": 2, "wraps": _wraps(desk, writer), "records": rotated, "replaced": replaced}

    refused = writer.browser.post(path, json=named(opened))
    assert (refused.status_code, refused.json()) == (409, {"error": "version_conflict"})
    assert _snapshot(desk, writer) == before
    assert writer.browser.post(path, json=named(again)).status_code == 200


def test_a_rotation_without_records(desk: Desk) -> None:
    reader = desk.scene.reader
    response = _rotate(reader, 2, [desk.wrap(reader, reader, 2, reader)], [])
    assert response.status_code == 200, response.text
    assert desk.audit("credential.rotate")[0][5] == {"epoch": 2, "records": 0}


def test_a_rotation_carries_a_primary_record_of_every_kind(desk: Desk) -> None:
    """A user with a primary record of every credential kind rotates them all in one request (contract checked); the
    `telegram_bot` record names its `bot_id`, and its row of `hub.telegram_bot_use` survives the rotation."""
    writer = desk.scene.writer
    stored: dict[str, Json] = {}
    for kind in sorted(records.KINDS):
        record = desk.record(writer, kind)
        body: Json = {"record": record, "expected_version": 0}
        if kind == records.TELEGRAM_BOT:
            body["bot_id"] = BOT_ID
        if kind == records.KAS:
            # while `org_kas` and `org_subscriptions` are on a user stores no `kas` record any more (`org_owned`,
            # ADR-418 as amended on 2026-12-23); one stored before stays the user's and its rotation carries it
            _stored_before(desk, writer, record)
        else:
            assert writer.browser.put(f"/v1/me/credentials/{kind}", json=body).status_code == 200, kind
        stored[kind] = record
    assert len(stored) == routes.ROTATION_RECORDS
    bot_use = "SELECT credential_id::text, owner_id::text, bot_id FROM hub.telegram_bot_use WHERE owner_id = %s"
    telegram = stored[records.TELEGRAM_BOT]["header"]["id"]
    assert desk.world.rows(bot_use, writer.id) == [(telegram, writer.id, BOT_ID)]
    response = _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, stored))
    assert response.status_code == 200, response.text
    listed = writer.browser.get("/v1/me/credentials").json()["credentials"]
    assert sorted((item["kind"], item["version"], item["epoch"]) for item in listed) == [
        (kind, 2, 2) for kind in sorted(records.KINDS)
    ]
    assert desk.audit("credential.rotate")[0][5] == {"epoch": 2, "records": len(records.KINDS)}
    assert desk.world.rows(bot_use, writer.id) == [(telegram, writer.id, BOT_ID)]


def test_a_rotation_beyond_one_record_per_kind_changes_nothing(desk: Desk) -> None:
    writer, stored = _setup(desk)
    before = _snapshot(desk, writer)
    rotated = _rotated(desk, writer, stored)
    too_many = (rotated * routes.ROTATION_RECORDS)[: routes.ROTATION_RECORDS + 1]
    response = _rotate(writer, 2, _wraps(desk, writer), too_many, extensions=NO_CONTRACT)
    refused = {"error": "request_invalid", "detail": {"pointers": ["/records"]}}
    assert (response.status_code, response.json()) == (400, refused)
    assert _snapshot(desk, writer) == before


def test_the_contract_bounds_the_records_like_the_hub() -> None:
    """The rotation request and the list of primary records both hold one record per credential kind."""
    api = ROOT / "contracts" / "api"
    rotate = json.loads((api / "me-credentials-rotate.request.json").read_text(encoding="utf-8"))
    listed = json.loads((api / "me-credentials-list.response.json").read_text(encoding="utf-8"))
    assert rotate["properties"]["records"]["maxItems"] == routes.ROTATION_RECORDS == len(records.KINDS)
    assert rotate["properties"]["replaced"]["maxItems"] == routes.ROTATION_RECORDS
    assert listed["properties"]["credentials"]["maxItems"] == routes.ROTATION_RECORDS


@pytest.mark.parametrize(
    ("case", "status", "body"),
    [
        ("bad_signature", 401, {"error": "signature_invalid"}),
        ("missing_record", 409, {"error": "version_conflict"}),
        ("extra_record", 409, {"error": "version_conflict"}),
        ("stale_version", 409, {"error": "version_conflict"}),
        ("old_epoch_record", 400, {"error": "epoch_stale"}),
        ("changed_id", 400, {"error": "request_invalid", "detail": {"pointers": ["/records"]}}),
        ("foreign_author", 400, {"error": "header_invalid"}),
        ("unknown_kind", 400, {"error": "header_invalid"}),
        ("no_header", 400, {"error": "header_invalid"}),
        ("epoch_skip", 409, {"error": "version_conflict", "detail": {"expected": 2}}),
        ("foreign_wrap_scope", 400, {"error": "request_invalid", "detail": {"pointers": ["/wraps/1"]}}),
        ("no_self_wrap", 400, {"error": "request_invalid", "detail": {"pointers": ["/wraps"]}}),
        ("unauthorized_wrap", 400, {"error": "wrap_unauthorized"}),
    ],
)
def test_a_refused_part_changes_nothing(desk: Desk, case: str, status: int, body: Json) -> None:
    writer, stored = _setup(desk)
    before = _snapshot(desk, writer)
    plan = Plan(desk, writer, stored)
    getattr(plan, case)()
    response = _rotate(writer, plan.epoch, plan.wraps, plan.records, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (status, body)
    assert _snapshot(desk, writer) == before


class Plan:
    """A valid rotation of the writer's two records and one way to break it per case."""

    def __init__(self, desk: Desk, writer: Actor, stored: dict[str, Json]) -> None:
        self.desk, self.writer, self.stored = desk, writer, stored
        self.records = _rotated(desk, writer, stored)
        self.wraps = _wraps(desk, writer)
        self.epoch = 2

    def _record(self, kind: str, version: int, epoch: int = 2, **options: Any) -> Json:
        if "record_id" not in options:
            options["record_id"] = self.stored[kind]["header"]["id"]
        options.setdefault("key", self.desk.key_only(self.writer, epoch))
        return self.desk.record(self.writer, kind, version=version, epoch=epoch, **options)

    def bad_signature(self) -> None:
        self.records[1] = dict(self.records[1], sig=self.records[0]["sig"])

    def missing_record(self) -> None:
        self.records = self.records[:1]

    def extra_record(self) -> None:
        self.records.append(self._record("anthropic_api_key", 1, record_id=None))

    def stale_version(self) -> None:
        self.records[1] = self._record("mailbox", 2)

    def old_epoch_record(self) -> None:
        self.records[0] = self._record("github", 2, epoch=1)

    def changed_id(self) -> None:
        self.records[0] = self._record("github", 2, record_id=None)

    def foreign_author(self) -> None:
        self.records[0] = self._record("github", 2, header={"author": self.desk.scene.reader.id})

    def unknown_kind(self) -> None:
        self.records[0] = {**self.records[0], "header": {**self.records[0]["header"], "kind": "ssh"}}

    def no_header(self) -> None:
        self.records[0] = {"ct": self.records[0]["ct"], "sig": self.records[0]["sig"]}

    def epoch_skip(self) -> None:
        self.epoch = 3

    def foreign_wrap_scope(self) -> None:
        self.wraps[1] = self.desk.wrap(self.writer, self.writer, 3, self.desk.scene.device)

    def no_self_wrap(self) -> None:
        self.wraps = self.wraps[1:]

    def unauthorized_wrap(self) -> None:
        self.wraps.append(self.desk.wrap(self.writer, self.writer, 2, self.desk.scene.stranger))


def test_a_committed_rotation_announces_the_owner_s_moved_candidate_lists(desk: Desk, monkeypatch: Any) -> None:
    """ADR-1963 section 2 (the coordinator's decision (b) of 2026-12-22): a committed rotation announces the prepared
    candidate lists with a record of its owner (`candidate_rows.moved`, owner the rotating user) after its commit; a
    refused rotation, which changes nothing, announces nothing."""
    moved: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: moved.append(ids))
    writer, stored = _setup(desk)
    refused = _rotate(writer, 3, _wraps(desk, writer, 3), _rotated(desk, writer, stored, 3))
    assert refused.status_code == 409, refused.text
    assert moved == []
    response = _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, stored))
    assert response.status_code == 200, response.text
    assert moved == [{"owner": UUID(writer.id)}]
