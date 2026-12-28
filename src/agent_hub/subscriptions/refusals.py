"""The history of the limits of one subscription (03-api.md section 4.8, SUB-LIMITS): the answer of `GET
/v1/subscriptions/{id}/limits`, read from the database at request time (owner rule 2026-12-10).

The hub keeps every limit it made of an access (`hub.access_limit`, `agent_hub.models.limits`) and every observation
of a session's gateway that made one (`hub.access_observation`); nothing deletes them (E-66). This module reads them
for the owner of a subscription record, newest first (`at`, then the limit's ID), `PAGE` limits at a time with
`next_cursor`:

- the record's access key, its ID (`store.access_keys`), and for the record a form without an ID means also the key of
  its owner its limits were kept under until 2026-12-27 (`limits.former_own_key`, `keys_of`); a limit of that key which
  the migration copied to the record is shown once;
- per limit its `kind` (`blocked`, `exhausted`, `deferred`, `refused_model`, `runner_refused`), `at`, `until`, the
  `model` of a `refused_model`, the `reason` (the runner's reason of a `runner_refused`, `retry_after` of a mark from a
  provider's wait), the record version it was made for (`identity`; null for a limit that outlives a renewal), and the
  `status` of the observation that made it (`401`, `403`, `429`, `402`, `model_not_in_plan`): a refusal of the same
  session and access at the same `at`, kept in the same push (`received_at` equals the limit's `created_at`,
  `limits.observe`), the one whose effect is the limit's kind first; nothing new is stored. The same push may keep a
  `success` row of the session (`limits.success`) with the same times: it made no limit and is never taken. A
  `runner_refused` limit has no observation (the runner's own check, `limits.refuse`): its `status` is null. The
  provider's own error text is stored nowhere (the gateway passes on the status only), so none is shown;
- the session that made it with its task, and - as `by_session` of `GET /v1/me/subscriptions/usage` (ADR-103 section
  5) - `readable`, the session's workgroup and organization and the device only when the caller reads that workgroup;
- `end`: what ended it (`end_of`), null while it holds.

Who reads it: only the owner of the record, as `GET /v1/subscriptions/{id}`: a member of an organization the record
is released to sees its state in `shared` of `GET /v1/me/subscriptions` but not the sessions of other people on it, so
any other caller gets `404 not_found`, as for an unknown record.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import Identity
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.models import limits
from agent_hub.orgs import rights
from agent_hub.subscriptions import ownuse
from agent_hub.subscriptions.store import KIND_FAMILIES, access_keys

Connection = psycopg.Connection[Any]

PAGE = 50
"""The limits of an answer without `limit`; `next_cursor` asks for the older ones."""
TOTAL_MAX = paging.CAP_LARGE
"""The most limits `total` counts exactly; the contract's `maximum` is one more."""
CURSOR_MAX = 256
"""The longest cursor (`maxLength` of `next_cursor` and of the request's `cursor` in the contract)."""
UNTIL, VERSION, READING, OTHER_VERSION = "until", "version", "reading", "other_version"
"""The causes of an end (`end_of`) besides those `hub.access_limit.ended_by` names (`reading`, `success`, `version`);
`other_version`: the limit was made for a version the record does not hold, so it does not hold."""
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_LIMITS = (
    "SELECT l.id, l.kind, l.at, l.until, l.ended_at, l.ended_by, l.model, l.reason, l.identity,"
    " l.session_id, l.device_id, o.status, s.task_id, s.wg_id, s.org_id, l.access_key"
    " FROM (SELECT x.* FROM unnest(%(keys)s::text[]) AS k(key) CROSS JOIN LATERAL (SELECT * FROM hub.access_limit a"
    " WHERE a.access_key = k.key AND (%(at)s::timestamptz IS NULL OR a.at < %(at)s"
    " OR (a.at = %(at)s AND a.id < %(id)s)) AND (k.key = %(record)s OR NOT EXISTS (SELECT 1 FROM hub.access_limit c"
    " WHERE c.access_key = %(record)s AND c.kind = a.kind AND c.at = a.at AND c.session_id = a.session_id"
    " AND c.model IS NOT DISTINCT FROM a.model)) ORDER BY a.at DESC, a.id DESC LIMIT %(limit)s) x"
    " ORDER BY x.at DESC, x.id DESC LIMIT %(limit)s) l"
    " LEFT JOIN LATERAL (SELECT x.status FROM hub.access_observation x WHERE l.kind <> 'runner_refused'"
    " AND x.session_id = l.session_id AND x.access_key = l.access_key AND x.at = l.at"
    " AND x.received_at = l.created_at AND x.status <> 'success'"
    " ORDER BY (x.effect = l.kind) DESC, x.id LIMIT 1) o ON true"
    " LEFT JOIN hub.session s ON s.id = l.session_id"
    " ORDER BY l.at DESC, l.id DESC"
)
"""The limits of a record's access keys, newest first, after the cursor `(at, id)` (none: from the newest): at most one
page of each key by its index, then the page of them all. `ended_by` is the
column of `20261214163844_access_limit_ended_by`, which the hub's own writers (`limits.read`, `limits.worked`,
`limits.renewed` and `limits.renewed_marks`) set."""
_TOTAL = (
    "SELECT count(*) FROM (SELECT 1 FROM unnest(%(keys)s::text[]) AS k(key) JOIN hub.access_limit a"
    " ON a.access_key = k.key WHERE k.key = %(record)s OR NOT EXISTS (SELECT 1 FROM hub.access_limit c"
    " WHERE c.access_key = %(record)s AND c.kind = a.kind AND c.at = a.at AND c.session_id = a.session_id"
    " AND c.model IS NOT DISTINCT FROM a.model) LIMIT %(bound)s) AS c"
)
"""The number of a record's limits over the keys and by the rule of `_LIMITS` (a limit the migration copied to the
record counts once), from the index `access_limit_key` and at most the bound (`TOTAL_MAX` + 1)."""


def keys_of(connection: Connection, identity: Identity) -> list[str]:
    """The keys whose limits are the record's history (module docstring)."""
    keys = access_keys(identity)
    if ownuse.unnamed(connection, identity.owner.id, identity.kind) == identity.id:
        keys.append(limits.former_own_key(identity.owner.id, KIND_FAMILIES.get(identity.kind)))
    return keys


@dataclass(frozen=True)
class Cursor:
    """Where a page begins: below the limit `(at, id)`."""

    at: datetime
    id: UUID


def cursor_text(at: datetime, limit_id: UUID) -> str:
    return b64u_encode(canonical({"at": (at - _EPOCH) // timedelta(microseconds=1), "id": str(limit_id)}))


def checked(cursor: str | None) -> Cursor | None:
    """The cursor of a request (`cursor_text`); anything else is `400 request_invalid` at `/cursor`: longer than the
    contract's `CURSOR_MAX` before anything is decoded, and also JSON nested too deep to read."""
    if cursor is None:
        return None
    try:
        if len(cursor) > CURSOR_MAX:
            raise ValueError("cursor too long")
        data = json.loads(b64u_decode(cursor))
        found = Cursor(_EPOCH + timedelta(microseconds=data["at"]), UUID(data["id"]))
        if cursor_text(found.at, found.id) == cursor:
            return found
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
        pass
    raise HubError("request_invalid", detail={"pointers": ["/cursor"]})


def _made_for(identity: Identity, made_for: str | None, at: datetime) -> tuple[str, datetime | None]:
    """How the record version a limit was made for (`made_for`, its `identity`; the limit made at `at`) stands to the
    record: `current` (no version named, or the record's version as `limits.active` compares it, as text: the limit
    may hold); `newer` (the record's version is greater) with the time of the write when the stored record tells it -
    every write of a subscription record raises the version by one and sets `updated_at`
    (`agent_hub.credentials.records`), so while it holds the next version the end is that write, which is never before
    the limit; the time of an older step is kept nowhere a reader reads, so it is None; or `other`: a version the
    record does not hold - a greater one (the observation named a version the record has not reached), one that is no
    plain version number, or an older one when the record's current version was written before the limit was made (the
    observation named an older version, whatever the gap) -, so the limit does not hold (`limits.active`) and never
    held as it stands. A current version written at the very time the limit was made counts as written after it: the
    limit ends at that write (the hub keeps no order within one instant), it is never `other`."""
    if made_for is None or made_for == str(identity.version):
        return "current", None
    number = int(made_for) if made_for.isascii() and made_for.isdigit() else None
    if number is None or str(number) != made_for or number > identity.version:
        return "other", None
    if identity.updated_at < at:
        return "other", None
    if identity.version != number + 1:
        return "newer", None
    return "newer", identity.updated_at


def end_of(
    identity: Identity,
    key: str,
    row: tuple[Any, ...],
    now: datetime,
) -> dict[str, Any] | None:
    """What ended one limit (`kind`, `until`, `ended_at`, `ended_by`, `identity` of `row`), null while it holds
    (`limits.active`, the same rule):

    - `ended_at` set: its cause as `ended_by` names it (`reading`, `success`, `version`); without it (an end made before
      that column existed, or the end of a block under a former key of its owner by the stored record, which was kept
      without a cause) `version` for a block under such a key (`limits.FORMER_OWN`: only a new version ended it) and
      `reading` for every other one (only a reading set it then, `limits.read`);
    - `until` passed (`until`);
    - a new version of the record (`version`), with the time of the write when it is the next version;

    the earliest of them by time. A new version whose time is unknown was written before the record's current version
    (`updated_at`), so it wins over every end after that write; an end at or before it may have come first and is
    named instead. A limit made for a version the record does not hold (`_made_for`: `other`) does not hold whatever
    else happened: `other_version` without a time."""
    kind, at, until, ended_at, ended_by, made_for = row[1], row[2], row[3], row[4], row[5], row[8]
    stands, written = _made_for(identity, made_for, at)
    if stands == "other":
        return {"cause": OTHER_VERSION, "at": None}
    newer = stands == "newer"
    found: list[tuple[datetime, str]] = []
    if ended_at is not None:
        derived = VERSION if key.startswith(limits.FORMER_OWN) and kind == limits.BLOCKED else READING
        found.append((ended_at, ended_by or derived))
    if until is not None and until <= now:
        found.append((until, UNTIL))
    if newer and written is not None:
        found.append((written, VERSION))
    first = min(found, key=lambda item: item[0], default=None)
    if newer and written is None and (first is None or first[0] > identity.updated_at):
        return {"cause": VERSION, "at": None}
    return None if first is None else {"cause": first[1], "at": format_time(first[0])}


def _item(identity: Identity, row: tuple[Any, ...], now: datetime, readable: bool) -> dict[str, Any]:
    limit_id, kind, at, until, _ended, _by, model, reason, made_for, session, device, status, task, wg, org, key = row
    return {
        "id": str(limit_id),
        "at": format_time(at),
        "kind": kind,
        "status": status,
        "model": model,
        "reason": reason,
        "identity": made_for,
        "until": None if until is None else format_time(until),
        "session_id": None if session is None else str(session),
        "task_id": None if task is None else str(task),
        "readable": readable,
        "wg_id": str(wg) if readable else None,
        "org_id": str(org) if readable else None,
        "device_id": str(device) if readable else None,
        "end": end_of(identity, key, row, now),
    }


def answer(
    connection: Connection,
    identity: Identity,
    caller: UUID,
    cursor: Cursor | None,
    now: datetime,
    *,
    size: int | None = None,
) -> dict[str, Any]:
    """`GET /v1/subscriptions/{id}/limits` of the caller's own record `identity` (module docstring). `size`: the
    `limit` of the request; the answer then also names `total`, every limit of the record whatever the cursor, which
    the caller reads in the same snapshot as the page (`agent_hub.db.snapshot`)."""
    limit = PAGE if size is None else size
    shown = {"keys": keys_of(connection, identity), "record": str(identity.id)}
    values = {
        **shown,
        "at": None if cursor is None else cursor.at,
        "id": None if cursor is None else cursor.id,
        "limit": limit + 1,
    }
    rows = connection.execute(_LIMITS, values).fetchall()
    page = rows[:limit]
    seen: dict[UUID, bool] = {}
    items = []
    for row in page:
        wg = row[13]
        if wg is not None and wg not in seen:
            seen[wg] = rights.wg_access(connection, wg, caller) is not None
        items.append(_item(identity, row, now, wg is not None and seen[wg]))
    last = page[-1] if len(rows) > limit else None
    total = {}
    if size is not None:
        counted = connection.execute(_TOTAL, {**shown, "bound": TOTAL_MAX + 1}).fetchone()
        assert counted is not None  # an aggregate always answers one row
        total = {"total": int(counted[0])}
    return {
        "subscription_id": str(identity.id),
        "primary": identity.primary,
        "version": identity.version,
        "at": format_time(now),
        "limits": items,
        "next_cursor": None if last is None else cursor_text(last[2], last[0]),
        **total,
    }
