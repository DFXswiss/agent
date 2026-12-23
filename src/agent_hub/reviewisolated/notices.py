"""The notices of the isolated review tasks as the hub hands them (ADR-1882 as amended on 2026-12-23, ADR-1316 P4).

They travel as notices of the kind `pull` (`agent_hub.notices.pull`, which lists them after its own orders and hands
their outcome here, `is_ours`): every runner of ADR-1316 P4 hands that kind to `session_id` as a platform prompt, so
this amendment needs no runner change (as the restart prompt of ADR-1495 travels as a notice of the kind `monitor`).

- the **prompt** of a started isolated task (`store.review_text`) to its newest main session once its start ended its
  turn (`idle`, `suspended`) on the requesting device, until it is delivered (`prompt_at`); its notice ID is the row's;
- the **notice to the parent's session** (`store.parent_text`) once the row is decided - started or refused - and
  once it ended, each until delivered (`told_at`, `end_told_at`), while that session has ended its turn on the
  requesting device. A notice ID of its own per stage and decision (`_key`), so a runner that keeps what it handed by
  notice and session hands the next one too.

`outcome`: `delivered` sets the column of the notice once; `held` and `refused` change nothing. A key that is no notice
of the session and device is `404 not_found`.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.errors import HubError

from . import store

LINE = "the platform runs Review 2 of a pull request in an isolated review task."
TURN_ENDED = ("idle", "suspended")
_PROMPTS = (
    "SELECT "
    + store.COLUMNS
    + ", s.id"
    + store.FROM
    + " JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = i.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
    " WHERE i.state = 'started' AND i.prompt_at IS NULL AND s.device_id = %s AND s.state = ANY(%s)"
    " ORDER BY i.started_at, i.id LIMIT %s"
)
"""The undelivered prompts of started isolated tasks whose newest main session ended its turn on the device (the
index `review_isolated_prompt`)."""
_TOLD = (
    "SELECT "
    + store.COLUMNS
    + ", i.decided_at, i.ended_at, i.outcome"
    + store.FROM
    + " JOIN hub.session s ON s.id = i.parent_session_id"
    " WHERE ((i.state IN ('started', 'refused') AND i.told_at IS NULL)"
    " OR (i.state = 'ended' AND i.end_told_at IS NULL))"
    " AND s.device_id = %s AND s.state = ANY(%s) ORDER BY i.ordered_at, i.id LIMIT %s"
)
"""The untold notices to parent sessions that ended their turn on the device (the index `review_isolated_parent`)."""


def _key(review: UUID, stage: str, at: datetime | None) -> UUID:
    """The notice ID of a stage of the notice to the parent (`told` with the decision's time, `ended` with the end's):
    a UUIDv7 with the row's time and bits of SHA-256 over the row, the stage and the time."""
    digest = bytearray(hashlib.sha256(f"review.isolated:{review}:{stage}:{at}".encode()).digest()[:16])
    digest[:6] = review.bytes[:6]
    digest[6] = 0x70 | (digest[6] & 0x0F)
    digest[8] = 0x80 | (digest[8] & 0x3F)
    return UUID(bytes=bytes(digest))


def _stage(row: store.Row, decided: datetime | None, ended: datetime | None) -> UUID:
    """The notice ID of the parent's notice of `row` now (`_key`)."""
    if row.state == store.ENDED:
        return _key(row.id, store.ENDED, ended)
    return _key(row.id, "told", decided)


def _item(key: UUID, session: UUID, text: str) -> dict[str, Any]:
    return {
        "id": str(key),
        "kind": "pull",
        "session_id": str(session),
        "prompt_id": str(prompt_id(key, session)),
        "text": text,
        "line": LINE,
        "covers": [str(key)],
    }


def listed(connection: Any, device: UUID, limit: int) -> list[dict[str, Any]]:
    """At most `limit` notices the device is to hand now (module docstring): the prompts first."""
    if limit < 1:
        return []
    found: list[dict[str, Any]] = []
    width = store.WIDTH
    for item in connection.execute(_PROMPTS, (device, list(TURN_ENDED), limit)).fetchall():
        row = store.row_of(item)
        found.append(_item(row.id, UUID(str(item[width])), store.review_text(row)))
    room = limit - len(found)
    if room < 1:
        return found
    for item in connection.execute(_TOLD, (device, list(TURN_ENDED), room)).fetchall():
        row = store.row_of(item)
        key = _stage(row, item[width], item[width + 1])
        text = store.parent_text(row, item[width + 2] if row.state == store.ENDED else None)
        found.append(_item(key, row.parent_session_id, text))
    return found


def is_ours(connection: Any, key: UUID, session: UUID) -> bool:
    """Whether `key` is a notice of this module for `session` (`agent_hub.notices.pull.outcome` asks first)."""
    return _find(connection, key, session) is not None


def _find(connection: Any, key: UUID, session: UUID) -> tuple[str, UUID] | None:
    """`(column, row)` of the notice `key` to `session`: the prompt of an isolated task (`prompt_at`), or a stage of
    the notice to the parent (`told_at`, `end_told_at`); None for any other key."""
    prompt = connection.execute(
        "SELECT i.id FROM hub.review_isolated i JOIN hub.session s ON s.task_id = i.task_id AND s.depth = 0"
        " WHERE i.id = %s AND s.id = %s",
        (key, session),
    ).fetchone()
    if prompt is not None:
        return "prompt_at", key
    for review, state, decided, ended in connection.execute(
        "SELECT id, state, decided_at, ended_at FROM hub.review_isolated WHERE parent_session_id = %s"
        " AND ((state IN ('started', 'refused') AND told_at IS NULL) OR (state = 'ended' AND end_told_at IS NULL))",
        (session,),
    ).fetchall():
        if state == store.ENDED and _key(review, store.ENDED, ended) == key:
            return "end_told_at", review
        if state != store.ENDED and _key(review, "told", decided) == key:
            return "told_at", review
    return None


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the notice `key` handed to `session` (module docstring)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    on_device = connection.execute(
        "SELECT 1 FROM hub.session WHERE id = %s AND device_id = %s", (session, device)
    ).fetchone()
    found = None if on_device is None else _find(connection, key, session)
    if found is None:
        raise HubError("not_found")
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    column, review = found
    # `column` is one of three names `_find` chose, never a value of the request
    changed = connection.execute(
        f"UPDATE hub.review_isolated SET {column} = %s WHERE id = %s AND {column} IS NULL RETURNING id",
        (now, review),
    ).fetchone()
    if changed is None:
        unchanged()
    return {"state": "delivered"}
