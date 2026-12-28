"""Test support of the prepared candidate lists of the access decision (ADR-1963, `agent_hub.models.candidate_rows`):
further subscriptions of one or more owners released for the scene's organization, sealed and signed as the credential
routes store them, each with a reading, and the MAC key of the test hub."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.models import verdict_key
from agent_hub.models.verdict_key import VerdictKey
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, org_further
from tests.platform.hub.orgs.support import REGISTERED, insert_identity
from tests.platform.hub.usage.support import window


def key_of(keys: Keys) -> VerdictKey:
    """The MAC key of the test hub's configuration (`verdict_key.derive`)."""
    config = keys.hub.config
    return verdict_key.derive(config.signing_key, config.hub_key_id)


def owners(keys: Keys, count: int) -> list[str]:
    """The scene's reader and `count - 1` further members of the organization, each registered, consenting and with
    access to the workgroup of the scene's device, so the device opens their records (`eligible_owners`)."""
    found = [keys.bill.scene.reader.id]
    [(wg,)] = keys.rows(
        "SELECT d.wg_id::text FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id WHERE d.device_id = %s"
        " AND w.org_id = %s AND d.unassigned_seq IS NULL ORDER BY d.wg_id LIMIT 1",
        keys.device.id,
        keys.org,
    )
    for _ in range(count - 1):
        user = str(uuid7())
        insert_identity(keys.hub.pool, user, Identity.generate(), keys.hub.clock())
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
            " VALUES (%s, %s, 'user', 'member', 0, true)",
            keys.org,
            user,
        )
        keys.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, user
        )
        found.append(user)
    return found


PROGRAM = "openai_subscription"
"""The kind of the second agent program's subscriptions."""


def programs(keys: Keys, count: int, *, forged: bool = False) -> list[UUID]:
    """`count` subscriptions of the second agent program the organization holds, the first one its primary record unless
    it has one, sealed and signed by its admin (`forged`: by a member who is none), each with a reading of its own;
    their IDs."""
    scene = keys.bill.scene
    author = scene.reader if forged else scene.admin
    held = keys.rows("SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", keys.org, PROGRAM)
    return [
        UUID(org_further(keys, author, float(number % 90), PROGRAM, primary=number == 0 and not held))
        for number in range(count)
    ]


def seeded(keys: Keys, kind: str, count: int, *, forged: bool = False) -> list[UUID]:
    """`count` subscriptions of the organization of one `kind`: further ones of its members (`seed`), or the ones of
    the second agent program it holds (`programs`)."""
    if kind == PROGRAM:
        return programs(keys, count, forged=forged)
    return seed(keys, owners(keys, 2), count, signer=Identity.generate().sig if forged else None)


def pin(keys: Keys, session: str) -> None:
    """The session's task is pinned to the second program's subscription (`hub.task_combination`, ADR-1027)."""
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', 'openai', 'subscription', %s FROM hub.session WHERE id = %s",
        T0,
        session,
    )


def ended(keys: Keys, record: UUID) -> None:
    """The subscription serves the organization no more: an empty use of either program is no row, as
    `agent_hub.subscriptions.store.set_use` writes it."""
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)


def seed(keys: Keys, holders: list[str], count: int, *, ct_bytes: int = 2048, signer: Any = None) -> list[UUID]:
    """`count` further subscriptions of `holders` in turn, released for the organization, sealed and signed as the
    credential routes store them (`ct_bytes` of ciphertext; `signer`: the signing key, the owner's registered one by
    default), each read with its own 5-hour window and week that reset later, and the owners' epoch 1; their IDs."""
    now = keys.hub.clock()
    stored, uses, readings, records = [], [], [], []
    for number in range(count):
        owner, record = holders[number % len(holders)], uuid7()
        fields = credential_format.new_header(
            id=record, owner=owner, kind="claude_subscription", version=1, epoch=1, author=owner, ts=format_time(T0)
        )
        sealed = credential_format.seal_credential(
            secrets.token_bytes(32), fields, secrets.token_bytes(ct_bytes), signer or REGISTERED[owner].sig
        )
        header = canonical(sealed["header"]).decode("ascii")
        ct, sig = b64u_decode(str(sealed["ct"])), b64u_decode(str(sealed["sig"]))
        stored.append((record, owner, header, ct, sig, now, now))
        uses.append((record, owner, json.dumps([keys.org]), T0))
        windows = [
            window("five_hour", float(number % 90), format_time(now + timedelta(hours=3, seconds=number))),
            window("seven_day", 10.0, format_time(now + timedelta(days=3, seconds=number))),
        ]
        fetched = now - timedelta(seconds=number + 1, milliseconds=number % 1000)
        readings.append((record, owner, json.dumps(windows), fetched, keys.device.id))
        records.append(UUID(str(record)))
    with keys.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
            " ON CONFLICT DO NOTHING",
            [(owner, T0) for owner in holders],
        )
        cursor.executemany(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary)"
            " VALUES (%s, %s, 'claude_subscription', 1, 1, %s, %s, %s, %s, 'user', %s, false)",
            stored,
        )
        cursor.executemany(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s, %s)",
            uses,
        )
        cursor.executemany(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, %s, false, %s, %s)",
            readings,
        )
    return records
