"""The webhooks and deliveries in the hub database (ADR-798 A1.2, A1.3a; ADR-1937 W1).

Migrations `0100_github_webhooks`, `0102_github_delivery_sealed`, `20261221213000_github_delivery_raw`,
`20261222181539_github_hook_kind` and `20261222203238_github_hook_delivered`.

- `create_hook`: a new hook of a GitHub owner with a fresh random secret (`SECRET_BYTES` from `secrets`), of the kind
  `owner` or, since 2026-12-22 (ADR-1937 W2, ADR-2032 S2), `app` with the App's ID (`APP`, `app_id`; `owner` then names
  the account the App belongs to); a rotation (an active hook of the same kind and the same owner, for an `app` hook the
  same App, `ROTATES`) keeps the older ones valid for `ROTATE_GRACE_S` and then retires them, so GitHub can be switched
  to the new secret without a gap. At most `MAX_ACTIVE` hooks are active at once.
- `retire_hook`: ends a hook now (its row stays, E-66).
- `active_secrets`: the hooks a delivery may be signed with at `now`, newest first (bounded by `MAX_ACTIVE`), with
  their kind and an `app` hook's App - the one statement the route made before (`ACTIVE_SECRETS`).
- `active_hook`: one hook by its key while it is active, without its secret (`ACTIVE_HOOK`), for the delivery ledger.
- `bound`: after the signature verified, `RAW_LOCK` and whether a public organization of the platform bound the
  delivery's installation to the `app` hook's App, in one statement (`BOUND_LOCK`, which says what that unverified
  binding protects and what not).
- `store_raw`: stores an accepted delivery of any event completely, in the clear, in one statement (ADR-1937 section
  4.4, `hub.github_delivery_raw`): `seq` one above the highest under `RAW_LOCK`, so commit order is `seq` order and the
  relay never passes a row committed later; a known delivery ID is a replay (None). Append-only (E-66).
- `store_received`: `store_raw` and the delivery's count `received` by its event in the same statement
  (`STORE_RECEIVED`), as the webhook route stores an accepted delivery (ADR-1191: one statement fewer).
- `announce`: tells the relays of every hub process, with the commit, that this transaction stored a delivery.
- `next_step`, `advance`: the relay's next stored delivery after its position and the move of that position
  (`hub.github_delivery_relay`, `agent_hub.webhooks.relay`); `relay_lock` keeps two relays from handing one delivery
  on twice, without waiting.
- `record`: stores a delivery of `deliveries.EVENTS` once in the feed of the platform devices (`seq` one above the
  highest under `LOCK`, so commit order is `seq` order); a known delivery ID is a replay (None). Its routed fields are
  kept there only sealed for the platform key (`sealed_fields`), as the devices read them; the relay writes it, no
  longer the request. The same statement moves its hook's kept deliveries and newest delivery (`RECORD`).
- `count`: counts a received delivery per UTC day and event (every event, ADR-1937 section 4.2), a refused one per UTC
  day and reason, a stored one whose hand-off to the pull reader failed (`HANDOFF_FAILED`,
  `agent_hub.pulls.handoff`) per UTC day and event (migration `20261214184152_handoff_failed_count`), and a relayed one
  the relay did not hand to the pull reader on purpose (`HANDOFF_SKIPPED`) per UTC day and reason (`SKIP_REASONS`,
  migration `20261222181539_github_hook_kind`).
- `next_step`, `NEXT_RAW`: the relay reads the kind of a stored delivery's hook in the statement that reads
  the row, and its own position in it as well, also when no row waits (ADR-2032 S1b).
- `feed`: the deliveries after a `seq` for the platform devices, and the active hooks with their last delivery, in one
  statement (`FEED`, ADR-1191).
- `hooks`: the list for an operator (never the secret), its figures read by key (`LISTED_HOOKS`), with each hook's
  kind and an `app` hook's App.
- `measure`: what the monitoring textfile shows (`agent_hub.storage.textfile`).
"""

from __future__ import annotations

import hashlib
import secrets as random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto import platformkey
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.http.timing import TimedConnection
from agent_hub.stream.bus import DELIVERY, DELIVERY_CHANNEL
from agent_hub.webhooks.deliveries import INSTALLATION_EVENTS, REPOSITORY_ACTIONS, Delivery

SECRET_BYTES = 32
MAX_ACTIVE = 20
"""Active hooks at most: a delivery is compared with every active secret."""
ROTATE_GRACE_S = 86_400
"""How long the older hooks of an owner stay valid after a new one is created (a rotation)."""
FEED_LIMIT = 500
MAX_LISTED = 100
"""Hooks in one list answer, newest first; `truncated` says that older ones were left out."""
LAG_WINDOW_S = 3600
"""The deliveries whose lag the textfile measures: those received in the last hour."""
LOCK = "SELECT pg_advisory_xact_lock(hashtext('hub.github_delivery'))"
RAW_LOCK = "SELECT pg_advisory_xact_lock(hashtext('hub.github_delivery_raw'))"
"""The order of arrival of `hub.github_delivery_raw`: held from the `seq` to the commit of one short insert."""
RELAY_LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.github_delivery_relay'))"
"""One relay at a time: a try, so a second relay (another hub process) never waits in a statement."""
HANDOFF_FAILED = "handoff_failed"
"""The outcome of a stored delivery whose hand-off to the pull reader failed; its reason is the event."""
HANDOFF_SKIPPED = "handoff_skipped"
"""The outcome of a relayed delivery the relay did not hand to the pull reader on purpose; its reason is one of
`SKIP_REASONS` (`relay.APP_HOOK_HANDOFF`, ADR-2032 S2)."""
APP_HOOK = "app_hook"
SKIP_REASONS = (APP_HOOK,)
"""The reasons of `HANDOFF_SKIPPED`, a closed set, so the counter stays bounded: `app_hook`, a delivery that came
through an `app` hook."""


OWNER, APP = "owner", "app"
"""The kinds of a hook (`hub.github_hook.kind`, ADR-1937 section 4.3): an `owner` hook speaks for its owner, an `app`
hook for an installation a public organization bound to its App (`bound`, `BOUND_LOCK`) - an unverified choice of that
organization's admin, so until ADR-2032 S5 its deliveries are stored and fed, never handed to the pull reader
(`relay.APP_HOOK_HANDOFF`)."""


@dataclass(frozen=True)
class Hook:
    id: UUID
    owner: str
    secret: bytes
    kind: str = OWNER
    app_id: int | None = None
    """The App of an `app` hook (`hub.github_hook.app_id`), None for an `owner` hook."""


@dataclass(frozen=True)
class Raw:
    """An accepted delivery as the hub stores it (`store_raw`): GitHub's IDs and headers, the body as received, and
    what it names (`deliveries.action_of`, `owner_of`, `repo_of`)."""

    delivery_id: str
    hook_id: UUID
    event: str
    action: str | None
    owner: str | None
    repository: str | None
    headers: dict[str, str]
    body: bytes
    digest: bytes
    """The SHA-256 of `body` (`body_digest`), computed before the lock is taken."""


def body_digest(body: bytes) -> bytes:
    """The SHA-256 a stored body is kept with (`hub.github_delivery_raw.digest`)."""
    return hashlib.sha256(body).digest()


@dataclass(frozen=True)
class Stored:
    """A stored delivery the relay hands on (`next_step`): its `seq`, IDs, event, body, time of arrival and the kind of
    the hook it came through."""

    seq: int
    delivery_id: str
    hook_id: UUID
    event: str
    body: bytes
    received_at: datetime
    kind: str = OWNER
    action: str | None = None
    repo: str | None = None
    """`action` and `repo` as the route stored them (`deliveries.action_of`, `deliveries.repo_of`), of every event."""


STORE_RAW = (
    "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body,"
    " size, digest, received_at) SELECT COALESCE(max(seq), 0) + 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s"
    " FROM hub.github_delivery_raw ON CONFLICT (delivery_id) DO NOTHING RETURNING seq"
)


def store_raw(connection: Any, raw: Raw, now: datetime, *, locked: bool = False) -> int | None:
    """Store an accepted delivery completely (module docstring); its `seq`, None for a delivery ID stored already.
    `locked`: the transaction holds `RAW_LOCK` already (`bound`)."""
    if not locked:
        connection.execute(RAW_LOCK)
    row = connection.execute(
        STORE_RAW,
        (
            raw.delivery_id,
            raw.hook_id,
            raw.event,
            raw.action,
            raw.owner,
            raw.repository,
            Jsonb(raw.headers),
            raw.body,
            len(raw.body),
            raw.digest,
            now,
        ),
    ).fetchone()
    return None if row is None else int(row[0])


STORE_RECEIVED = (
    "WITH raw AS (" + STORE_RAW + "), counted AS (INSERT INTO hub.github_delivery_count (day, outcome, reason, count)"
    " SELECT %s, 'received', %s, 1 FROM raw ON CONFLICT (day, outcome, reason)"
    " DO UPDATE SET count = hub.github_delivery_count.count + 1) SELECT seq FROM raw"
)
"""`STORE_RAW` and, in the same statement, the count of the stored delivery by its event (`count` with the outcome
`received`, nothing for a delivery ID stored already): the webhook route's store, one statement instead of two
(ADR-1191)."""


def store_received(connection: Any, raw: Raw, now: datetime, *, locked: bool = False) -> int | None:
    """`store_raw` with the delivery counted `received` by its event in the same statement (`STORE_RECEIVED`): the
    webhook route's store. Its `seq`, None for a delivery ID stored already (counted nothing)."""
    if not locked:
        connection.execute(RAW_LOCK)
    row = connection.execute(
        STORE_RECEIVED,
        (
            raw.delivery_id,
            raw.hook_id,
            raw.event,
            raw.action,
            raw.owner,
            raw.repository,
            Jsonb(raw.headers),
            raw.body,
            len(raw.body),
            raw.digest,
            now,
            now.date(),
            raw.event,
        ),
    ).fetchone()
    return None if row is None else int(row[0])


ANNOUNCE = "SELECT pg_notify(%s, %s)"


def announce(connection: Any) -> None:
    """Announce the delivery this transaction stored to the relays of every hub process (`agent_hub.webhooks.jobs`),
    with its commit and never on a rollback: in a hub process the live bus sends the message right after the commit
    (`TimedConnection.hold`, `agent_hub.stream.bus`: a transaction that notifies itself holds one lock of the whole
    server until its commit is on the disk, ADR-1191), so the request runs no statement for it; a connection without a
    bus notifies in the transaction, and PostgreSQL delivers it at the commit (as `agent_hub.events.notify`)."""
    if isinstance(connection, TimedConnection) and connection.carrier is not None:
        connection.hold([DELIVERY])
    else:
        connection.execute(ANNOUNCE, (DELIVERY_CHANNEL, DELIVERY))


def relay_lock(connection: Any) -> bool:
    """Take the relay's lock for this transaction; False when another relay holds it (`RELAY_LOCK`)."""
    return bool(connection.execute(RELAY_LOCK).fetchone()[0])


NEXT_RAW = (
    "SELECT p.seq, r.seq, r.delivery_id, r.hook_id, r.event, r.body, r.received_at, COALESCE(h.kind, 'owner'),"
    " r.action, r.repository, p.installation_seq FROM hub.github_delivery_relay p"
    " LEFT JOIN LATERAL (SELECT x.seq, x.delivery_id, x.hook_id, x.event, x.body, x.received_at, x.action, x.repository"
    " FROM hub.github_delivery_raw x WHERE x.seq > p.seq ORDER BY x.seq LIMIT 1) r ON true"
    " LEFT JOIN hub.github_hook h ON h.id = r.hook_id WHERE p.id = 1"
)
"""The relay's position and its next stored delivery with the kind of its hook, in the one statement that reads them
(a join on the hook's primary key, ADR-2032 S2): the relay decides the hand-off by the kind without a statement of its
own, and a pass that finds nothing more still knows the position (the echo of the hub's writes compares it, ADR-2032
S1b). `hook_id` has no foreign key, so a row of a hook the hub does not know is relayed as an `owner` hook's, as every
row was before."""


def next_step(connection: Any) -> tuple[int, int, Stored | None]:
    """The relay's position, the newest delivery up to it that told of a change of an installation (0: none,
    `advance`) and the first stored delivery after it, None when it has handed on every one (`NEXT_RAW`)."""
    row = connection.execute(NEXT_RAW).fetchone()
    if row is None:  # no position row: the migration writes it, so only a broken database lacks it
        return 0, 0, None
    position, seq, delivery_id, hook_id, event, body, received, kind, action, repo, installation = row
    if seq is None:
        return int(position), int(installation), None
    found = Stored(
        int(seq), str(delivery_id), UUID(str(hook_id)), str(event), bytes(body), received, str(kind), action, repo
    )
    return int(position), int(installation), found


def advance(connection: Any, seq: int, now: datetime, *, installation: bool = False) -> None:
    """Move the relay's position to `seq` (forward only). `installation`: that delivery told of a change of an
    installation (`deliveries.changes_installation`), which is kept with the position, so every process of the hub sees
    it, also when this one stops before it asks GitHub (`agent_hub.webhooks.relay`, `SEEN`)."""
    connection.execute(
        "UPDATE hub.github_delivery_relay SET seq = %(seq)s, relayed_at = %(now)s,"
        " installation_seq = CASE WHEN %(installation)s THEN %(seq)s ELSE installation_seq END"
        " WHERE id = 1 AND seq < %(seq)s",
        {"seq": seq, "now": now, "installation": installation},
    )


ONLY_SPACED = (
    "SELECT NOT EXISTS (SELECT 1 FROM hub.github_delivery_raw x LEFT JOIN hub.github_hook h ON h.id = x.hook_id"
    " WHERE x.seq > %s AND x.seq <= %s AND (x.event = ANY (%s)"
    " OR (x.event = 'repository' AND x.action = ANY (%s) AND COALESCE(h.kind, 'owner') <> 'app')))"
)
"""A range of the primary key: what the relays handed on since this process last read their position."""


def only_spaced(connection: Any, after: int, upto: int) -> bool:
    """Whether the stored deliveries after `after` up to `upto` that changed what an installation reaches were all
    `repository` deliveries of an `app` hook, whose asks of GitHub are spaced (`relay.Step.spaced`)."""
    values = (after, upto, sorted(INSTALLATION_EVENTS), sorted(REPOSITORY_ACTIONS))
    return bool(connection.execute(ONLY_SPACED, values).fetchone()[0])


def _active(now: datetime) -> tuple[str, dict[str, Any]]:
    return "(retired_at IS NULL OR retired_at > %(now)s)", {"now": now}


ACTIVE_SECRETS = (
    "SELECT id, owner, secret, kind, app_id FROM hub.github_hook WHERE {where}"
    " ORDER BY created_at DESC, id DESC LIMIT %(n)s"
)
"""The active hooks, newest first, with their kind and an `app` hook's App: the one statement the webhook route makes
before the signature is verified, as before the kinds (ADR-2032 section 9); nothing of the delivery is read for it."""


def active_secrets(connection: Any, now: datetime) -> list[Hook]:
    """The hooks that verify a delivery at `now`, newest first, each with its kind and an `app` hook's App
    (`ACTIVE_SECRETS`)."""
    where, params = _active(now)
    rows = connection.execute(ACTIVE_SECRETS.format(where=where), {**params, "n": MAX_ACTIVE}).fetchall()
    return [
        Hook(UUID(str(row[0])), str(row[1]), bytes(row[2]), str(row[3]), None if row[4] is None else int(row[4]))
        for row in rows
    ]


ACTIVE_HOOK = "SELECT id, owner, kind, app_id FROM hub.github_hook WHERE id = %(id)s AND {where}"
"""One active hook by its key (`active_hook`)."""


def active_hook(connection: Any, hook_id: UUID, now: datetime) -> Hook | None:
    """The hook `hook_id` while it is active at `now`, None otherwise; without its secret, for a reader that checks no
    signature (`agent_hub.deliveryledger.contents`)."""
    where, params = _active(now)
    row = connection.execute(ACTIVE_HOOK.format(where=where), {**params, "id": hook_id}).fetchone()
    if row is None:
        return None
    return Hook(UUID(str(row[0])), str(row[1]), b"", str(row[2]), None if row[3] is None else int(row[3]))


BOUND_LOCK = (
    "SELECT pg_advisory_xact_lock(hashtext('hub.github_delivery_raw')), EXISTS (SELECT 1 FROM hub.github_app a"
    " JOIN hub.credential c ON c.id = a.identity_id JOIN hub.org o ON o.id = c.owner_id"
    " WHERE a.app_id = %s AND a.installation_id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND NOT o.private)"
)
"""`RAW_LOCK` and, in the same statement, whether a public organization of the platform has bound `installation` to
the App (`bound`): the first statement of the store transaction of an `app` hook's delivery, after its signature was
verified, so the route keeps its statements and reads the binding only for a delivery GitHub signed. One lookup in
the partial index `github_app_installations` (`app_id`, `installation_id`), so its cost does not grow with the
bindings.

The binding is no proof (ADR-2032 S2, Review 1 of #2092): `hub.github_app.installation_id` is the choice an active
admin of a public organization made with `PUT /v1/github-identities/{id}/installation`, written without a GitHub call
(`agent_hub.github.identities.set_installation`). What it protects: a delivery is stored only when GitHub signed it with
this App's webhook secret - so the installation exists and belongs to this App - and some public organization of the
platform named that installation. What it does not: it proves neither that the organization owns that installation nor
that it installed it. That is acceptable until package S5 replaces it by GitHub's own installation facts
(`gh_installation`, fed by the `installation` deliveries) because storing grants no read right: an `app` hook's
delivery is never handed to the pull reader (`relay.APP_HOOK_HANDOFF`); the platform devices read its routed fields
sealed in their feed; an operator sees counts."""


def bound(connection: Any, app_id: int, installation: int) -> bool:
    """Take `RAW_LOCK` and answer whether `installation` is bound to the App `app_id` (`BOUND_LOCK`); the caller then
    stores with `store_raw(..., locked=True)` or counts the refusal in the same transaction."""
    return bool(connection.execute(BOUND_LOCK, (app_id, installation)).fetchone()[1])


ROTATES = {
    OWNER: "kind = 'owner' AND owner = %(owner)s",
    APP: "kind = 'app' AND app_id = %(app_id)s",
}
"""The hooks a new one rotates (module docstring): an `owner` hook those of the same owner, an `app` hook those of the
same App - so a new `app` hook never ends the `owner` hook of the account its App belongs to, nor the reverse."""


def create_hook(
    connection: Any, owner: str, user: UUID, now: datetime, *, kind: str = OWNER, app_id: int | None = None
) -> tuple[UUID, bytes, list[UUID]]:
    """A new hook of `owner` (module docstring), of `kind`, with `app_id` for an `app` hook: `(id, secret, the hooks
    it rotates)`."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.github_hook'))")
    where, params = _active(now)
    count = connection.execute(f"SELECT count(*) FROM hub.github_hook WHERE {where}", params).fetchone()
    if int(count[0]) >= MAX_ACTIVE:
        raise HubError("quota_exceeded")
    until = now + timedelta(seconds=ROTATE_GRACE_S)
    rotated = connection.execute(
        f"UPDATE hub.github_hook SET retired_at = %(until)s WHERE {ROTATES[kind]}"
        " AND (retired_at IS NULL OR retired_at > %(until)s) RETURNING id",
        {"until": until, "owner": owner, "app_id": app_id},
    ).fetchall()
    hook_id = UUID(uuid7(int(now.timestamp() * 1000)))
    secret = random.token_bytes(SECRET_BYTES)
    connection.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (hook_id, owner, secret, now, user, kind, app_id),
    )
    return hook_id, secret, sorted(UUID(str(row[0])) for row in rotated)


def retire_hook(connection: Any, hook_id: UUID, now: datetime) -> bool:
    """End the hook now; False when there is no such active hook."""
    where, params = _active(now)
    found = connection.execute(
        f"UPDATE hub.github_hook SET retired_at = %(now)s WHERE id = %(id)s AND {where} RETURNING id",
        {**params, "id": hook_id},
    ).fetchone()
    return found is not None


def sealed_fields(connection: Any, seq: int, found: Delivery) -> tuple[int | None, str | None]:
    """`(epoch, sealed)`: the routed fields of delivery `seq` sealed for the newest certified epoch of the platform key
    (`platformkey.seal_github_delivery`); `(None, None)` without a certified epoch or when the delivery names nothing to
    route by - the hub keeps no repository, commit or pull request in the clear."""
    fields: dict[str, object] = {
        "head_sha": found.head_sha,
        "number": found.number,
        "repo": found.repo,
        "state": found.state,
    }
    if all(value is None for value in fields.values()):
        return None, None
    newest = connection.execute("SELECT epoch, kem FROM hub.platform_key ORDER BY epoch DESC LIMIT 1").fetchone()
    if newest is None:
        return None, None
    epoch = int(newest[0])
    return epoch, platformkey.seal_github_delivery(bytes(newest[1]), epoch=epoch, seq=seq, fields=fields)


RECORD = (
    "WITH fed AS (INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, epoch, sealed, sent_at,"
    " received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING hook_id, received_at)"
    " INSERT INTO hub.github_hook_delivered AS k (hook_id, deliveries, last_received_at)"
    " SELECT hook_id, 1, received_at FROM fed ON CONFLICT (hook_id) DO UPDATE SET deliveries = k.deliveries + 1,"
    " last_received_at = GREATEST(k.last_received_at, EXCLUDED.last_received_at)"
)
"""The feed's one write: the row of the feed and, in the same statement, its hook's kept figures
(`hub.github_hook_delivered`, migration `20261222203238_github_hook_delivered`): one more delivery and the newest time
of arrival, one keyed upsert, so the operator's list reads them by key (`LISTED_HOOKS`) instead of counting the feed
(the violation V-PR2114 of `docs/platform/hub-call-inventory.md`)."""


def record(connection: Any, delivery_id: str, hook: UUID, found: Delivery, now: datetime) -> int | None:
    """Store a verified delivery; its `seq`, None for a delivery ID that is stored already (a replay)."""
    connection.execute(LOCK)
    if connection.execute("SELECT 1 FROM hub.github_delivery WHERE delivery_id = %s", (delivery_id,)).fetchone():
        return None
    top = connection.execute("SELECT COALESCE(max(seq), 0) FROM hub.github_delivery").fetchone()
    seq = int(top[0]) + 1
    epoch, sealed = sealed_fields(connection, seq, found)
    connection.execute(RECORD, (seq, delivery_id, hook, found.event, found.action, epoch, sealed, found.sent_at, now))
    return seq


def count(connection: Any, outcome: str, reason: str, now: datetime) -> None:
    """Count one delivery for the UTC day of `now`: `received` by its event, `refused` by the reason, `HANDOFF_FAILED`
    by its event."""
    connection.execute(
        "INSERT INTO hub.github_delivery_count (day, outcome, reason, count) VALUES (%s, %s, %s, 1)"
        " ON CONFLICT (day, outcome, reason) DO UPDATE SET count = hub.github_delivery_count.count + 1",
        (now.date(), outcome, reason),
    )


def _item(row: Sequence[Any]) -> dict[str, Any]:
    seq, event, action, epoch, sealed, received = row
    item: dict[str, Any] = {"seq": int(seq), "event": str(event), "received_at": format_time(received)}
    for name, value in (("action", action), ("epoch", epoch), ("sealed", sealed)):
        if value is not None:
            item[name] = value
    return item


FEED_HOOKS = (
    "SELECT h.owner, max(k.last_received_at) FROM hub.github_hook h"
    " LEFT JOIN hub.github_hook_delivered k ON k.hook_id = h.id"
    " WHERE h.kind = 'owner' AND {where} GROUP BY h.owner ORDER BY h.owner"
)
"""The active `owner` hooks' owners with their last delivery, read by key from the figures the feed's write keeps
(`RECORD`), so a read of the feed never grows with the deliveries of the past (every device reads it after each hint).
Until #5665 it looked for each hook's last row in the feed itself. PostgreSQL walked the feed backwards by `seq` for it,
and for a hook without deliveries for a day that was every row of that day, each time. An `app` hook names no owner
whose webhooks are live, so it is not listed (ADR-2032 S2)."""


FEED = (
    "SELECT (SELECT COALESCE(max(seq), 0) FROM hub.github_delivery), (SELECT max(epoch) FROM hub.platform_key),"
    " p.seqs, p.events, p.actions, p.epochs, p.sealed, p.received, o.owners, o.lasts"
    " FROM (SELECT array_agg(d.seq ORDER BY d.seq) AS seqs, array_agg(d.event ORDER BY d.seq) AS events,"
    " array_agg(d.action ORDER BY d.seq) AS actions, array_agg(d.epoch ORDER BY d.seq) AS epochs,"
    " array_agg(d.sealed ORDER BY d.seq) AS sealed, array_agg(d.received_at ORDER BY d.seq) AS received"
    " FROM (SELECT seq, event, action, epoch, sealed, received_at FROM hub.github_delivery"
    " WHERE seq > %(after)s ORDER BY seq LIMIT %(limit)s) d) p,"
    " (SELECT array_agg(f.owner ORDER BY f.owner) AS owners, array_agg(f.last ORDER BY f.owner) AS lasts"
    " FROM (" + FEED_HOOKS + ") f (owner, last)) o"
)
"""The feed's one statement (`feed`, ADR-1191): the current end, the newest epoch of the platform key, the page after
`after` (one probe of `github_delivery_pkey` and at most `limit` rows of it, oldest first) and the active `owner` hooks'
owners with their last delivery (`FEED_HOOKS`: one row of `hub.github_hook_delivered` per hook) - one row, each list as
an array in `seq` or owner order, so a read of the feed is one round trip at one snapshot and holds a thread and a
connection of the device lane (`agent_hub.http.timing.TimedExecutor`, `agent_hub.db.pool.HubPool`) for that one
statement, without a transaction around it, at each of the about five reads a second of the platform devices."""


def feed(connection: Any, after: int | None, now: datetime, limit: int = FEED_LIMIT) -> dict[str, Any]:
    """`{events, next, more, epoch, hooks}`: the deliveries after `after` (oldest first, at most `limit`; without
    `after` none, only `next`, the current end, so a device that starts reads from now on), `next` the `seq` to ask
    after, `epoch` the platform key's epoch new deliveries are sealed for (`sealed_fields`; absent while none is
    certified, so a device knows whether it can route what comes), and the active hooks' owners with the time of their
    last delivery (`delivered_at`: a runner of before the sealing reads `last_delivery_at` and so never counts an owner
    live against this hub, whose events it cannot route - the hub is updated first, ADR-758 section 6). One statement
    (`FEED`)."""
    where, params = _active(now)
    page = {"after": 0, "limit": 0} if after is None else {"after": after, "limit": limit}
    found = connection.execute(FEED.format(where=where), {**params, **page}).fetchone()
    top, newest, seqs, kinds, actions, epochs, sealed, received, owners, lasts = found
    rows = zip(seqs or (), kinds or (), actions or (), epochs or (), sealed or (), received or (), strict=True)
    events = [_item(row) for row in rows]
    following = events[-1]["seq"] if events else (int(top) if after is None else max(after, 0))
    return {
        "events": events,
        "next": following,
        "more": after is not None and len(events) == limit,
        **({} if newest is None else {"epoch": int(newest)}),
        "hooks": [
            {"owner": str(owner), **({} if last is None else {"delivered_at": format_time(last)})}
            for owner, last in zip(owners or (), lasts or (), strict=True)
        ],
    }


LISTED_HOOKS = (
    "SELECT h.id, h.owner, h.created_at, h.retired_at, COALESCE(k.deliveries, 0), k.last_received_at, h.kind,"
    " h.app_id FROM hub.github_hook h LEFT JOIN hub.github_hook_delivered k ON k.hook_id = h.id"
    " ORDER BY h.created_at DESC, h.id DESC LIMIT %s"
)
"""The operator's list (`hooks`): each hook's deliveries and newest delivery read by its key from the figures the feed's
write keeps (`RECORD`), so the list no longer grows with the feed (V-PR2114 of `docs/platform/hub-call-inventory.md`;
until then it counted every feed row of each hook: 126 to 152 ms at 975,000 feed rows). Since ADR-2032 S2 (#2092) also
each hook's kind and an `app` hook's App, two columns of the hook's own row."""


def hooks(connection: Any, now: datetime) -> tuple[list[dict[str, Any]], bool]:
    """The hooks, newest first, at most `MAX_LISTED`, with their kind (an `app` hook with its App), their deliveries and
    their last one (never the secret), and whether older ones were left out (`LISTED_HOOKS`)."""
    rows = connection.execute(LISTED_HOOKS, (MAX_LISTED + 1,)).fetchall()
    found = []
    for hook_id, owner, created, retired, count, last, kind, app_id in rows[:MAX_LISTED]:
        item: dict[str, Any] = {
            "id": str(hook_id),
            "owner": str(owner),
            "kind": str(kind),
            "created_at": format_time(created),
            "active": retired is None or retired > now,
            "deliveries": int(count),
        }
        if app_id is not None:
            item["app_id"] = int(app_id)
        if retired is not None:
            item["retired_at"] = format_time(retired)
        if last is not None:
            item["last_delivery_at"] = format_time(last)
        found.append(item)
    return found, len(rows) > MAX_LISTED


@dataclass(frozen=True)
class Measure:
    """The textfile's figures (`agent_hub.storage.textfile`): deliveries by event, refusals by reason (all time), the
    lag of the last `LAG_WINDOW_S` (seconds from the time the payload names to the receipt; the largest and the sum and
    count, so a rate gives the mean), the failed hand-offs to the pull reader by event and the skipped ones by reason
    (all time)."""

    received: tuple[tuple[str, int], ...]
    refused: tuple[tuple[str, int], ...]
    lag_max: float
    lag_sum: float
    lag_count: int
    handoff_failed: tuple[tuple[str, int], ...] = ()
    handoff_skipped: tuple[tuple[str, int], ...] = ()


def measure(connection: Any, now: datetime) -> Measure:
    counted = connection.execute(
        "SELECT outcome, reason, sum(count) FROM hub.github_delivery_count GROUP BY outcome, reason"
        " ORDER BY outcome, reason"
    ).fetchall()
    received = [(reason, total) for outcome, reason, total in counted if outcome == "received"]
    refusals = [(reason, total) for outcome, reason, total in counted if outcome == "refused"]
    failed = [(reason, total) for outcome, reason, total in counted if outcome == HANDOFF_FAILED]
    skipped = [(reason, total) for outcome, reason, total in counted if outcome == HANDOFF_SKIPPED]
    lag = connection.execute(
        "SELECT COALESCE(max(x), 0), COALESCE(sum(x), 0), count(x) FROM (SELECT GREATEST(EXTRACT(EPOCH FROM"
        " (received_at - sent_at)), 0) AS x FROM hub.github_delivery WHERE sent_at IS NOT NULL AND received_at > %s) l",
        (now - timedelta(seconds=LAG_WINDOW_S),),
    ).fetchone()
    return Measure(
        tuple((str(event), int(count)) for event, count in received),
        tuple((str(reason), int(count)) for reason, count in refusals),
        float(lag[0]),
        float(lag[1]),
        int(lag[2]),
        tuple((str(event), int(count)) for event, count in failed),
        tuple((str(reason), int(count)) for reason, count in skipped),
    )
