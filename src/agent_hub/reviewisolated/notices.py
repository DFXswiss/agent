"""The notices of the isolated review tasks as the hub hands them (ADR-1882 as amended on 2026-12-23, ADR-1316 P4).

They travel as notices of the kind `pull` (`agent_hub.notices.pull`, which lists them after its own orders and hands
their outcome here, `is_ours`): every runner of ADR-1316 P4 hands that kind to `session_id` as a platform prompt, so
this amendment needs no runner change (as the restart prompt of ADR-1495 travels as a notice of the kind `monitor`).

- the **prompt** of a started isolated task (`store.review_text`) to its newest main session once its start ended its
  turn (`idle`, `suspended`) on the requesting device, until it is delivered (`prompt_at`); its notice ID is the row's;
- the **notice to the parent task's newest main session** (`store.parent_text`) once the row is decided - started or
  refused -, once the isolated task handed its verified record over (the parent posts it), and once it ended, each
  until delivered (`told_at`, `handed_told_at`, `end_told_at`), while that session has ended its turn on the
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
_RESTING = (
    "s.device_id = %s AND s.depth = 0 AND s.state IN ('idle', 'suspended')"
    " AND NOT EXISTS (SELECT 1 FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " AND (n.created_at, n.id) > (s.created_at, s.id))"
)
"""A main session `s` of the device that ended its turn and is its task's newest: read from the device's live main
sessions (the partial index `session_device_live`, whose predicate the literal states and depth imply), never from all
rows of the table, so the listing does not grow with the isolated reviews of ended sessions (KONZEPT E-66 keeps
them)."""
_PROMPTS = (
    "SELECT "
    + store.COLUMNS
    + ", s.id FROM hub.session s JOIN hub.review_isolated i ON i.task_id = s.task_id"
    " JOIN hub.core_repo r ON r.id = i.repo_id WHERE "
    + _RESTING
    + " AND i.state = 'started' AND i.prompt_at IS NULL ORDER BY i.started_at, i.id LIMIT %s"
)
"""The undelivered prompts of started isolated tasks whose newest main session ended its turn on the device (then the
partial index `review_isolated_prompt` by task)."""
_UNTOLD = (
    "((i.state IN ('started', 'refused') AND i.told_at IS NULL)"
    " OR (i.state = 'ended' AND i.end_told_at IS NULL AND i.end_notice)"
    " OR (i.handed_at IS NOT NULL AND i.handed_told_at IS NULL AND i.state = 'started'))"
)
"""A row with a notice to its parent not delivered yet (the condition of the index `review_isolated_parent`)."""
_STAGE_COLUMNS = ", i.state, i.decided_at, i.told_at IS NULL, i.handed_at, i.handed_told_at IS NULL, i.ended_at"
_TOLD = (
    "SELECT "
    + store.COLUMNS
    + ", i.outcome"
    + _STAGE_COLUMNS
    + ", s.id FROM hub.session s JOIN hub.review_isolated i ON i.parent_task_id = s.task_id"
    " JOIN hub.core_repo r ON r.id = i.repo_id WHERE "
    + _RESTING
    + " AND "
    + _UNTOLD
    + " LIMIT %s"
)
"""The untold notices to the parent tasks whose newest main session ended its turn on the device (then the partial
index `review_isolated_parent` by parent task): the parent's newest main session is told, also when the session that
asked for the reviewer has ended since (a subagent or a session the hub replaced). Without an order, so the statement
stops at the limit: a notice not listed now is listed with a later fetch, once these are delivered."""
TOLD, HANDED, ENDED = "told_at", "handed_told_at", "end_told_at"
"""The stages of the notice to the parent, by the column its delivery sets: the decision (started or refused), the
hand-over of the record, the end."""


def _key(review: UUID, stage: str, at: datetime | None) -> UUID:
    """The notice ID of a stage of the notice to the parent with the time of its fact: a UUIDv7 with the row's time and
    bits of SHA-256 over the row, the stage and the time."""
    digest = bytearray(hashlib.sha256(f"review.isolated:{review}:{stage}:{at}".encode()).digest()[:16])
    digest[:6] = review.bytes[:6]
    digest[6] = 0x70 | (digest[6] & 0x0F)
    digest[8] = 0x80 | (digest[8] & 0x3F)
    return UUID(bytes=bytes(digest))


def _stage(review: UUID, facts: tuple[Any, ...]) -> tuple[str, UUID] | None:
    """The stage of the parent's notice of a row now and its notice ID, from `_STAGE_COLUMNS` (state, decided_at, told
    is open, handed_at, handed told is open, ended_at): the end first, then the decision, then the hand-over; None
    without an open one."""
    state, decided, told_open, handed, handed_open, ended = facts
    if state == store.ENDED:
        return ENDED, _key(review, "ended", ended)
    if told_open:
        return TOLD, _key(review, "told", decided)
    if handed is not None and handed_open:
        return HANDED, _key(review, "handed", handed)
    return None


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
    for item in connection.execute(_PROMPTS, (device, limit)).fetchall():
        row = store.row_of(item)
        found.append(_item(row.id, UUID(str(item[width])), store.review_text(row)))
    room = limit - len(found)
    if room < 1:
        return found
    for item in connection.execute(_TOLD, (device, room)).fetchall():
        row = store.row_of(item)
        staged = _stage(row.id, tuple(item[width + 1 : width + 7]))
        if staged is None:
            continue
        stage, key = staged
        outcome = item[width] if stage == ENDED else None
        text = store.parent_text(row, outcome, handed=stage == HANDED)
        found.append(_item(key, UUID(str(item[width + 7])), text))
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
    for item in connection.execute(
        "SELECT i.id" + _STAGE_COLUMNS + " FROM hub.session s JOIN hub.review_isolated i ON i.parent_task_id = s.task_id"
        " WHERE s.id = %s AND s.depth = 0 AND " + _UNTOLD,
        (session,),
    ).fetchall():
        staged = _stage(item[0], tuple(item[1:]))
        if staged is not None and staged[1] == key:
            return staged[0], item[0]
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
    # `column` is one of four names `_find` chose, never a value of the request
    changed = connection.execute(
        f"UPDATE hub.review_isolated SET {column} = %s WHERE id = %s AND {column} IS NULL RETURNING id",
        (now, review),
    ).fetchone()
    if changed is None:
        unchanged()
    return {"state": "delivered"}
