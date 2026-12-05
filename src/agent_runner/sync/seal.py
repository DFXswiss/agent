"""Sealing of outbox events (04-crypto.md section 5.12, 05-runner.md section 2.3).

An `event` item is stored as a draft (`outbox.event_draft`) and sealed at its first push attempt: the writer chooses
the **current** epoch of the scope (the highest epoch whose key the device holds), sets `author` to the device ID and
`lh` to its verified log head of the org, encrypts the body JSON and signs with the device key. The sealed event is
stored and reused for every retry. After `status:"reseal"` the item is sealed again with an epoch **newer** than the
refused one (`min_epoch`); while the device holds no such key yet, sealing returns None and the push waits for the
reconcile loop (RUN-03) to fetch the new wrap.

`check_draft` runs the header and size checks at `enqueue` time with placeholder values, so a draft that could
never be sealed is refused before it takes an `origin_seq` (a gapless stream cannot skip an item locally).

`StoreSealer` reads the scope keys (`runner.scope_key`, sealed with the storage key) and the verified log head
(`runner.log_head`) that the reconcile steps of RUN-03 maintain; another implementation of `Sealer` may be injected.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg import AsyncConnection

from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.errors import fail
from agent_runner.crypto.event import max_ct_bytes, new_header, seal_event
from agent_runner.crypto.storage import open_local, scope_key_context

AEAD_TAG_BYTES = 16
_PLACEHOLDER_AUTHOR = "00000000-0000-7000-8000-000000000000"


class Sealer(Protocol):
    async def seal(
        self, conn: AsyncConnection[Any], draft: Mapping[str, Any], *, min_epoch: int = 1
    ) -> dict[str, object] | None: ...


def _fields(header: Mapping[str, Any], *, epoch: int, author: str, lh: int) -> dict[str, object]:
    return new_header(
        id=header["id"],
        org=header["org"],
        scope=header["scope"],
        scope_id=header["scope_id"],
        epoch=epoch,
        author=author,
        kind=header["kind"],
        ts=header["ts"],
        lh=lh,
        wg=header["wg"],
        task=header["task"],
        session=header["session"],
        ref=header["ref"],
    )


def check_draft(draft: Mapping[str, Any]) -> None:
    """E1 header formats and the E8 size limit of a draft (`CryptoError` `header_invalid`/`non_ascii`/
    `size_exceeded`)."""
    fields = _fields(draft["header"], epoch=1, author=_PLACEHOLDER_AUTHOR, lh=0)
    if len(body_json(draft["body"])) + AEAD_TAG_BYTES > max_ct_bytes(fields):
        fail("size_exceeded")


class StoreSealer:
    """Seals with the scope keys and log heads of the runner store."""

    def __init__(self, *, storage_key: bytes, device_id: str, signing_key: Ed25519PrivateKey) -> None:
        self._storage_key = storage_key
        self._device_id = device_id
        self._signing_key = signing_key

    async def seal(
        self, conn: AsyncConnection[Any], draft: Mapping[str, Any], *, min_epoch: int = 1
    ) -> dict[str, object] | None:
        header = draft["header"]
        cur = await conn.execute(
            "SELECT epoch, key_ct FROM runner.scope_key WHERE scope = %s AND scope_id = %s AND epoch >= %s "
            "ORDER BY epoch DESC LIMIT 1",
            (header["scope"], header["scope_id"], min_epoch),
        )
        key_row = await cur.fetchone()
        cur = await conn.execute("SELECT seq FROM runner.log_head WHERE org_id = %s", (header["org"],))
        head_row = await cur.fetchone()
        if key_row is None or head_row is None:
            return None
        epoch = int(key_row[0])
        context = scope_key_context(header["scope"], header["scope_id"], epoch)
        scope_key = open_local(self._storage_key, "scope_key", context, bytes(key_row[1]))
        fields = _fields(header, epoch=epoch, author=self._device_id, lh=int(head_row[0]))
        return seal_event(scope_key, fields, body_json(draft["body"]), self._signing_key)
