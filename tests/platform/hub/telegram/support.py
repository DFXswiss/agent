"""Test support of the hub's Telegram suite (ADR-706).

`Bot` is the owner of a hosted orchestrator (ADR-320; one per user, ADR-763: the Telegram channel runs on the device of
the user's hosted orchestrator, `GET /v1/me/orchestrator` `orchestrator`, also when closed) whose newest main session
works on a platform device, built on
the scene of `tests/platform/hub/agents/test_orchestrator.py` (private organization, platform device, session); the
device is assigned to the organization's default workgroup (as a platform device's own `device_assign_org` projects it,
ADR-471), so it is eligible for the owner's `CK`, which is stored as epoch 1, and its runner announced the Telegram
bridge (`announce`, `features.TELEGRAM`). It adds

- `record(...)`: a `telegram_bot` record sealed under the owner's `CK` whose body carries the obviously fake token
  `FAKE_TOKEN` (the hub only sees ciphertext), signed by its author (the owner or the device);
- `put(...)` / `device_put(...)`: the owner's and the device's writes with the plaintext `bot_id`;
- `rotate(record)`: the owner's `CK` rotation with its self-wrap (W3) and the record re-encrypted;
- `link(...)` / `answer(...)`: the `telegram.link` envelope (payload `{code_hash}`) and the device's final response;
- `status(...)`: the bridge's report `PUT /v1/device/telegram/{owner}` (for the session the hub names unless a test
  names another), `serving_session()` and `claimed()`;
- `hosted(...)` / `forget()`: the owner's one hosted orchestrator (a user has at most one row, ADR-763 and the index of
  `0097_hosted_orchestrator_one_per_user`: to name another task, `forget()` first), and none at all.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from agent_hub.agents import hosted
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import request as request_format
from agent_hub.crypto import wrap as wrap_format
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import TELEGRAM
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from tests.platform.hub.agents.test_orchestrator import Scene, build, execute
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

Json = dict[str, Any]
NO_CONTRACT = {"contract": False}
FAKE_TOKEN = "123456789:FAKE-test-token-not-real-000000000000"
"""An obviously fake bot token of the Telegram form only (digits, colon, at least 30 characters)."""
BOT_ID = 123456789
"""The numeric prefix of `FAKE_TOKEN`."""
BOT_NAME = "fake_canary_bot"
"""A body field that must never appear in plaintext at the hub either."""
CODE = "7Q3K9M2X"
"""A fake link code (8 Crockford-32 characters); the hub only sees its sealed hash."""
KIND = "telegram_bot"
LINK = "telegram.link"


def body(bot_id: int = BOT_ID, *, token: str = FAKE_TOKEN, accounts: list[Json] | None = None) -> Json:
    """The plaintext body of a `telegram_bot` record (`contracts/credentials/telegram_bot.json`)."""
    return {
        "token": token,
        "bot_id": bot_id,
        "bot_username": BOT_NAME,
        "accounts": accounts or [],
        "notice_confirmed_at": "2026-11-21T12:00:00.000Z",
    }


def code_hash(code: str = CODE) -> str:
    """`b64u(SHA-256("telegram-link\\0" || code))`, the payload of a `telegram.link`."""
    return b64u_encode(hashlib.sha256(b"telegram-link\0" + code.encode()).digest())


def eligible(hub: HubHarness, org: str, wg: str, device: Actor) -> None:
    """The device as an assigned member of the organization's workgroup (the projection of the membership log), with a
    runner that announced the Telegram bridge (`features.TELEGRAM`)."""
    execute(
        hub,
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 1)",
        org,
        device.id,
    )
    execute(hub, "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 1)", wg, device.id)
    announce(hub, device, TELEGRAM)


def announce(hub: HubHarness, device: Actor, *features: str) -> None:
    """The features the device's runner announced on its last connection (`device.features`)."""
    execute(hub, "UPDATE hub.device SET features = %s WHERE id = %s", list(features), device.id)


@dataclass
class Bot:
    """The owner of a hosted orchestrator with its device and credential key (module docstring)."""

    scene: Scene
    keys: dict[int, bytes]
    """The owner's `CK` per epoch."""

    @classmethod
    def build(cls, world: World, fleet: Fleet) -> Bot:
        scene = build(world, fleet)
        hub = world.hub
        made = cls(scene, {1: secrets.token_bytes(32)})
        made.hosted(scene.task, 1)
        eligible(hub, scene.draft.id, scene.draft.default_wg, scene.device)
        execute(
            hub,
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
            " ON CONFLICT DO NOTHING",
            scene.user.id,
            hub.clock(),
        )
        return made

    def hosted(self, task: str, number: int) -> None:
        """`task` as the owner's one hosted orchestrator, now, with `number` (the rows `hosted.mark` writes: the row of
        `hub.hosted_orchestrator_task`, at most one per user since ADR-763, and the table of `0053_hosted_orchestrator`
        names it)."""
        now = self.hub.clock()
        execute(
            self.hub,
            "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, %s)",
            task,
            self.user.id,
            now,
            number,
        )
        execute(
            self.hub,
            "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
            self.user.id,
            task,
            now,
        )
        # the snapshot a hosted orchestrator's task gets at its creation (`tasks.service._profile_snapshot`): it marks
        # the agent of its session as the orchestrator's (`agents.keys.resolve_agent`)
        snapshot = Jsonb(BUILTIN[ORCHESTRATOR].as_json())
        execute(self.hub, "UPDATE hub.task SET agent_profile = %s WHERE id = %s", snapshot, task)

    def forget(self) -> None:
        """The owner without any hosted orchestrator (no row in either table)."""
        execute(self.hub, "DELETE FROM hub.hosted_orchestrator_task WHERE user_id = %s", self.user.id)
        execute(self.hub, "DELETE FROM hub.hosted_orchestrator WHERE user_id = %s", self.user.id)

    @property
    def hub(self) -> HubHarness:
        return self.scene.hub

    @property
    def world(self) -> World:
        return self.scene.world

    @property
    def user(self) -> Actor:
        return self.scene.user

    @property
    def device(self) -> Actor:
        return self.scene.device

    def client(self, device: Actor | None = None) -> SignedClient:
        return self.scene.device_client(device)

    def other_device(self, *, assigned: bool = True) -> Actor:
        """Another platform device, eligible for the owner unless `assigned` is False."""
        device = self.world.device("platform")
        if assigned:
            eligible(self.hub, self.scene.draft.id, self.scene.draft.default_wg, device)
        return device

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)

    # --- records ---

    def record(
        self,
        *,
        version: int = 1,
        record_id: str | None = None,
        author: Actor | None = None,
        sealed: Json | None = None,
        epoch: int = 1,
    ) -> Json:
        writer = author or self.user
        fields = credential_format.new_header(
            id=record_id or uuid7(),
            owner=self.user.id,
            kind=KIND,
            version=version,
            epoch=epoch,
            author=writer.id,
            ts=format_time(self.hub.clock()),
        )
        plaintext = json.dumps(sealed or body(), sort_keys=True).encode()
        key = self.keys.setdefault(epoch, secrets.token_bytes(32))
        return credential_format.seal_credential(key, fields, plaintext, writer.identity.sig)

    def rotate(self, record: Json) -> httpx.Response:
        """`CK` rotation to the next epoch with the owner's self-wrap and the record re-encrypted (version + 1)."""
        owner, epoch = self.user, max(self.keys) + 1
        header = record["header"]
        rotated = self.record(version=header["version"] + 1, record_id=header["id"], epoch=epoch)
        sealed = wrap_format.wrap_key(
            owner.identity.kem_public(),
            scope="cred",
            scope_id=owner.id,
            epoch=epoch,
            recipient=owner.id,
            key=self.keys[epoch],
        )
        signature = wrap_format.sign_wrap(
            owner.identity.sig, scope="cred", scope_id=owner.id, epoch=epoch, recipient=owner.id, wrap=sealed
        )
        wrap = {
            "scope": "cred",
            "scope_id": owner.id,
            "epoch": epoch,
            "recipient_id": owner.id,
            "wrap": sealed,
            "sig": signature,
        }
        sent = {"epoch": epoch, "wraps": [wrap], "records": [rotated]}
        return owner.browser.post("/v1/me/credentials/rotate", json=sent)

    def put(self, record: Json, expected: int, bot_id: int | None = BOT_ID, **options: Any) -> httpx.Response:
        sent: Json = {"record": record, "expected_version": expected}
        if bot_id is not None:
            sent["bot_id"] = bot_id
        return self.user.browser.put(f"/v1/me/credentials/{KIND}", json=sent, **options)

    def stored(self) -> list[tuple[Any, ...]]:
        """The owner's mirror row `(credential_id, bot_id, state, refused, blocked, state_at, device_id)` that is not
        removed (E-66: `removed()` names the removed ones)."""
        return self.rows(
            "SELECT credential_id::text, bot_id, state, refused, blocked, state_at, device_id::text"
            " FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NULL",
            self.user.id,
        )

    def removed(self) -> list[tuple[Any, ...]]:
        """The owner's removed mirror rows `(credential_id, bot_id, claimed, removed_at)`, oldest first."""
        return self.rows(
            "SELECT credential_id::text, bot_id, claimed, removed_at FROM hub.telegram_bot_use"
            " WHERE owner_id = %s AND removed_at IS NOT NULL ORDER BY removed_at",
            self.user.id,
        )

    def created(self) -> Json:
        """The owner's first record, stored."""
        record = self.record()
        response = self.put(record, 0)
        assert response.status_code == 200, response.text
        return record

    def device_put(
        self,
        record: Json,
        expected: int,
        request_id: str,
        bot_id: int | None = BOT_ID,
        *,
        device: Actor | None = None,
        **options: Any,
    ) -> httpx.Response:
        sent: Json = {"record": record, "expected_version": expected, "request_id": request_id}
        if bot_id is not None:
            sent["bot_id"] = bot_id
        return self.client(device).put(f"/v1/device/credentials/{self.user.id}/{KIND}", json=sent, **options)

    # --- the link request ---

    def link(self, device: Actor | None = None, *, kind: str = LINK, sender: Actor | None = None) -> Json:
        """A `telegram.link` (or another `kind` of request with the same payload) to the device, signed by `sender`
        under its own ID (default: the owner; an agent of the owner signs as itself, ADR-082)."""
        target, signer = device or self.device, sender or self.user
        fields: Json = {
            "v": 1,
            "id": uuid7(),
            "user": signer.id,
            "device": target.id,
            "kind": kind,
            "follows": "",
            "ts": format_time(self.hub.clock()),
            "enc_alg": request_format.ENC_ALG,
        }
        plaintext = json.dumps({"code_hash": code_hash()}).encode()
        return request_format.seal_request(fields, target.identity.kem_public(), plaintext, signer.identity.sig)

    def send(self, envelope: Json, client: SignedClient | None = None, **options: Any) -> httpx.Response:
        return (client or self.user.browser).post("/v1/device-requests", json={"envelope": envelope}, **options)

    def linked(self) -> str:
        """An open `telegram.link` to the hosted orchestrator's device; its ID."""
        envelope = self.link()
        response = self.send(envelope)
        assert response.status_code == 200, response.text
        return str(envelope["header"]["id"])

    def answer(self, request_id: str) -> httpx.Response:
        """The device's final response to the link (success inside the ciphertext)."""
        fields: Json = {
            "v": 1,
            "id": uuid7(),
            "user": self.user.id,
            "device": self.device.id,
            "kind": LINK,
            "in_reply_to": request_id,
            "seq": 1,
            "final": True,
            "ts": format_time(self.hub.clock()),
            "enc_alg": request_format.ENC_ALG,
        }
        plaintext = json.dumps({"linked": True}).encode()
        user_kem, device_sig = self.user.identity.kem_public(), self.device.identity.sig
        envelope = request_format.seal_response(fields, user_kem, plaintext, device_sig)
        return self.client().post(f"/v1/device/requests/{request_id}/responses", json={"envelope": envelope})

    # --- the status ---

    def status(
        self,
        state: str = "ok",
        refused: int = 0,
        blocked: int = 0,
        *,
        owner: str | None = None,
        device: Actor | None = None,
        session: str | None = None,
        bot_id: int | None = None,
        record_id: str | None = None,
        record_version: int | None = None,
        **options: Any,
    ) -> httpx.Response:
        """The report of `device` for `session` (default: the session the hub names, `serving_session`, or the scene's
        session without one) with the record and version the device checked, and with `ok` the `bot_id` its `getMe`
        confirmed (default: the ones the owner's row and its stored record name, as an honest device of an honest owner
        reports them; without a row `BOT_ID` and a new record at version 1)."""
        named = session or self.serving_session() or self.scene.session
        stored = self.rows(
            "SELECT u.bot_id, u.credential_id::text, c.version FROM hub.telegram_bot_use u"
            " JOIN hub.credential c ON c.id = u.credential_id WHERE u.owner_id = %s AND u.removed_at IS NULL",
            self.user.id,
        )
        row = stored[0] if stored else (BOT_ID, uuid7(), 1)
        sent: Json = {
            "session_id": named,
            "state": state,
            "refused": refused,
            "blocked": blocked,
            "record_id": str(row[1]) if record_id is None else record_id,
            "record_version": int(row[2]) if record_version is None else record_version,
        }
        if state == "ok":
            sent["bot_id"] = int(row[0]) if bot_id is None else bot_id
        return self.client(device).put(f"/v1/device/telegram/{owner or self.user.id}", json=sent, **options)

    def stored_version(self) -> int:
        """The version of the owner's stored `telegram_bot` record."""
        return int(
            self.rows("SELECT version FROM hub.credential WHERE owner_id = %s AND kind = %s", self.user.id, KIND)[0][0]
        )

    def serving_session(self) -> str | None:
        """The newest main session of the user's hosted orchestrator that has a device (`hosted.channel`), None
        without."""
        with self.hub.pool.connection() as connection:
            found = hosted.channel(connection, uuid.UUID(self.user.id))
        return None if found is None else str(found[0])

    def claimed(self) -> bool:
        """Whether the owner's row (not removed) claims its bot."""
        query = "SELECT claimed FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NULL"
        return bool(self.rows(query, self.user.id)[0][0])

    def me(self, client: SignedClient | None = None) -> Json:
        response = (client or self.user.browser).get("/v1/me/telegram")
        assert response.status_code == 200, response.text
        return dict(response.json())
