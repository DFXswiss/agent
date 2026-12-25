"""Reads of a task this device wiped (ADR-776 section 4, 03-api.md section 8.1).

The wipe of a closed task (`taskwipe.wipe`) deletes the task's kept read events (`runner.read_event`: its prompts,
outputs and task whiteboard) and its `task.meta` and `task.agent_name` (`runner.profile_event`). The hub still holds
them, and a session of another task - or of the task once it is reopened - may read them (`get_task_messages`,
`get_whiteboard` level `task`, the titles of `list_tasks`, `get_task` and `get_context` and of the harness context of a
session start (`sessions.start`), the agent name of `get_context`), each only while the device keeps no such event of
the task since (`sessions.profiles.kept`). So the wipe leaves a mark per workgroup scope (`mark`, table
`runner.read_refetch`, migration `0082_read_refetch`): the range of scope sequence numbers to ask again (`from_seq`
exclusive, `upto_seq` the scope's inbox cursor at the wipe), named by a digest of the task ID (`tag`), never the ID -
nothing in the store names the wiped task.

A read of a marked task asks the hub for that range again (`fetch`: `GET /v1/device/pull?cursor=<scope>:<seq>
&kinds=<the read's kinds>&limit=`, the inbox's pull narrowed to the read's kinds, which the hub never records as a
drain) and keeps only the task's events, each checked like the inbox checks it (`inbox.pull` steps 1-3: scope and
header E1/E2, `lh` within the verified log, E3-E5 with the author's right at `lh`): only in memory, for this answer,
never stored again. An event the device cannot verify now (its `lh` beyond the verified head, a refused one) is left
out. A hub that cannot be reached, or answers out of contract, refuses the read `unavailable` rather than answering
with a chat that silently lacks the task's history; so does a range the hub still has `more` of after `PAGES_MAX`
pages (logged `runner.queries refetch_cut`), never a part of it. A prompt this device withdrew is left out after the
wipe as before it: the wipe keeps a digest of each withdrawn prompt's event ID with the mark (`withdrawn_tags`, table
`runner.read_refetch_withdrawn`), and `projection.messages` drops a fetched prompt with such a digest. The titles and
agent names of the task are the `task.meta` and `task.agent_name` the device kept (as `sessions.profiles` chose them):
the mark keeps their scope positions (`title_seq`, `agent_name_seq`), and a read asks the hub for exactly that event,
one request per name (`latest_name`); a name the device never kept costs no request, one kept without its position
(0) is chosen from the whole scope up to the mark. A task that was never wiped has no mark and costs no request;
events after `upto_seq` reach the device through the inbox as usual.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.events import check_event
from agent_runner.inbox.pull import BEGIN_KINDS, TARGET, parse_page, start_of
from agent_runner.orgs.book import OrgBook, book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.queries import projection
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sessions import profiles
from agent_runner.store.pool import reader
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TAG_PREFIX = b"agent-runner/read-refetch\x00"
PAGE_LIMIT = 200
PAGES_MAX = 4000
"""Pages one read asks for at most (a mark spans the task's lifetime); a longer range refuses the read `unavailable`
(`device_api.HUB_UNAVAILABLE`). The hub answers at most 1 MiB a page, before #2704 4 MiB, and a page read from the disk
may end after one statement of 50 events instead of 200 (`agent_hub.events.read`): with four times the pages a read
reaches as far as it did with 1000: 4 GiB, or 200,000 events when every page comes from the disk and up to 800,000 when
none does; only where a statement of large events ends at 256 KiB may a page read from the disk hold less."""
TITLE, AGENT_NAME = "task.meta", profiles.AGENT_NAME
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")


@dataclass(frozen=True)
class Mark:
    from_seq: int
    upto_seq: int
    title_seq: int | None = None
    """The position of the task's newest kept `task.meta` (`latest_name`): None none kept, 0 kept without one."""
    agent_name_seq: int | None = None
    """The same for its `task.agent_name`."""


def tag(task_id: str) -> bytes:
    """The digest a mark names its task by (module docstring)."""
    return hashlib.sha256(TAG_PREFIX + task_id.encode("ascii")).digest()


async def mark(conn: AsyncConnection[Any], task_id: str) -> int:
    """Mark each workgroup scope the task has kept read or profile events in, inside the wipe's transaction before they
    are deleted (module docstring); the number of scopes."""
    cursor = await conn.execute(
        "SELECT scope_id::text, min(scope_seq), max(scope_seq) FROM runner.read_event"
        " WHERE task_id = %s AND scope = 'wg' GROUP BY scope_id",
        (task_id,),
    )
    found: dict[str, tuple[int | None, int]] = {
        str(s): (int(low), int(high)) for s, low, high in await cursor.fetchall()
    }
    cursor = await conn.execute(
        "SELECT scope_id::text, kind, max(coalesce(scope_seq, 0)) FROM runner.profile_event"
        " WHERE object_id = %s AND kind = ANY(%s) GROUP BY scope_id, kind",
        (task_id, [TITLE, AGENT_NAME]),
    )
    names: dict[tuple[str, str], int] = {}
    for scope_id, kind, seq in await cursor.fetchall():
        # the mark reaches the profile events too: the wipe deletes none beyond it (`taskwipe.wipe.UP_TO_MARK`)
        low, high = found.get(str(scope_id), (None, 0))
        found[str(scope_id)] = (low, max(high, int(seq)))
        names[(str(scope_id), str(kind))] = int(seq)
    if not found:
        return 0
    cursor = await conn.execute(
        "SELECT scope_id::text, scope_seq FROM runner.inbox_cursor WHERE scope_id = ANY(%s::uuid[])", (sorted(found),)
    )
    pulled = {str(scope_id): int(seq) for scope_id, seq in await cursor.fetchall()}
    for scope_id, (low, high) in sorted(found.items()):
        upto = max(pulled.get(scope_id, 0), high)
        start = upto if low is None else low - 1  # no chat or whiteboard event: only the title is asked for
        await conn.execute(
            "INSERT INTO runner.read_refetch (scope_id, task_tag, from_seq, upto_seq, title_seq, agent_name_seq)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (scope_id, task_tag) DO UPDATE SET"
            " from_seq = LEAST(runner.read_refetch.from_seq, EXCLUDED.from_seq),"
            " upto_seq = GREATEST(runner.read_refetch.upto_seq, EXCLUDED.upto_seq),"
            " title_seq = GREATEST(runner.read_refetch.title_seq, EXCLUDED.title_seq),"
            " agent_name_seq = GREATEST(runner.read_refetch.agent_name_seq, EXCLUDED.agent_name_seq)",
            (scope_id, tag(task_id), start, upto, names.get((scope_id, TITLE)), names.get((scope_id, AGENT_NAME))),
        )
    await withdrawn_tags(conn, task_id)
    return len(found)


async def withdrawn_tags(conn: AsyncConnection[Any], task_id: str) -> int:
    """Keep a digest of the event ID of each prompt of the task this device withdrew (`runner.prompt_withdrawal`, which
    the wipe deletes) in `runner.read_refetch_withdrawn` (`projection.withdrawn_tag`, never the ID), so a refetched
    chat leaves them out as the kept one did (module docstring); the number of digests."""
    cursor = await conn.execute(
        "SELECT w.event_id::text FROM runner.prompt_withdrawal w WHERE EXISTS (SELECT 1 FROM runner.read_event e"
        " WHERE e.event_id = w.event_id AND e.task_id = %(task)s) OR EXISTS (SELECT 1 FROM runner.prompt_event p"
        " WHERE p.event_id = w.event_id AND p.task_id = %(task)s)",
        {"task": task_id},
    )
    tags = sorted(projection.withdrawn_tag(str(row[0])) for row in await cursor.fetchall())
    for event_tag in tags:
        await conn.execute(
            "INSERT INTO runner.read_refetch_withdrawn (event_tag) VALUES (%s) ON CONFLICT DO NOTHING", (event_tag,)
        )
    return len(tags)


async def marked(conn: AsyncConnection[Any], scope_id: str, task_id: str, kinds: Collection[str] = ()) -> Mark | None:
    """The range of the scope to ask the hub again for the task: its wipe mark, widened to the start of the scope when
    the device began the scope at its present position (`begun`, module docstring) and `kinds` holds a kind the begin
    did not load (`inbox.pull.BEGIN_KINDS`); None when there is nothing to ask."""
    cursor = await conn.execute(
        "SELECT from_seq, upto_seq, title_seq, agent_name_seq FROM runner.read_refetch"
        " WHERE scope_id = %s AND task_tag = %s",
        (scope_id, tag(task_id)),
    )
    row = await cursor.fetchone()
    found = None if row is None else Mark(int(row[0]), int(row[1]), row[2], row[3])
    begun = await start_of(conn, scope_id) if set(kinds) - set(BEGIN_KINDS) else 0
    if begun == 0:
        return found
    if found is None:
        return Mark(0, begun)
    return Mark(0, max(found.upto_seq, begun), found.title_seq, found.agent_name_seq)


def _uuid(header: Mapping[str, object], name: str) -> str | None:
    value = header.get(name)
    return value if isinstance(value, str) and _UUID_RE.fullmatch(value) else None


def verified(
    book: OrgBook, item: Any, *, org_id: str, scope_id: str, task_id: str, kinds: Collection[str]
) -> projection.Stored | None:
    """The pulled event as a kept one when it is the task's, of `kinds`, and verifies (module docstring); else None."""
    event = item.event
    header = event.get("header") if isinstance(event, dict) else None
    if not isinstance(header, dict) or (header.get("org"), header.get("scope"), header.get("scope_id")) != (
        org_id,
        "wg",
        scope_id,
    ):
        return None
    if header.get("kind") not in kinds or header.get("task") != task_id:
        return None
    log = book.log(org_id)
    lh = header.get("lh")
    if log is None or not isinstance(lh, int) or lh > log.head.seq:
        return None  # not verifiable with the log this device holds now
    try:
        checked, _rule = check_event(event, log, excluded=book.excluded(org_id), support=book.support_roster())
    except CryptoError:
        return None
    author, ts = str(checked["author"]), str(checked["ts"])
    return projection.Stored(
        event_id=str(checked["id"]),
        kind=str(checked["kind"]),
        scope="wg",
        scope_id=scope_id,
        scope_seq=item.scope_seq,
        task_id=task_id,
        ref=_uuid(header, "ref"),
        author_id=author,
        ts=ts,
        received_at=item.received_at if _TIME_RE.fullmatch(item.received_at) else ts,
        author_sig=book.author_sig(org_id, lh, author),
        sealed=event,
    )


async def fetch(
    context: Any, *, org_id: str, scope_id: str, task_id: str, kinds: Collection[str], after: int = 0
) -> list[projection.Stored]:
    """The task's verified events of `kinds` in its mark of `scope_id`, from the hub, after `after`; [] for a task
    without a mark (module docstring)."""
    sync = runtime(context)
    if sync is None:
        return []
    async with store_session(reader(context.pool)) as conn:
        found = await marked(conn, scope_id, task_id, kinds)
    if found is None:
        return []
    return await _pull(
        context,
        sync,
        org_id=org_id,
        scope_id=scope_id,
        task_id=task_id,
        kinds=kinds,
        position=max(found.from_seq, after),
        upto=found.upto_seq,
        limit=PAGE_LIMIT,
    )


async def _pull(
    context: Any,
    sync: Any,
    *,
    org_id: str,
    scope_id: str,
    task_id: str,
    kinds: Collection[str],
    position: int,
    upto: int,
    limit: int,
) -> list[projection.Stored]:
    """The task's verified events of `kinds` of `scope_id` after `position` up to `upto`, `limit` a page."""
    book = book_for(context)
    events: list[projection.Stored] = []
    # the hub narrows the scope to the task (`task`, ADR-538 section 6a): the read costs the task's events, never the
    # scope's history
    query = f"&kinds={','.join(sorted(kinds))}&limit={limit}&task={task_id}"
    pages = 0
    try:
        while position < upto:
            if pages == PAGES_MAX:
                context.log.write(f"runner.queries refetch_cut scope={scope_id} pages={PAGES_MAX}\n")
                context.log.flush()
                raise HUB_UNAVAILABLE
            pages += 1
            items, more = parse_page(await sync.client.request("GET", f"{TARGET}?cursor={scope_id}:{position}{query}"))
            moved = False
            for item in items:
                if item.scope_id != scope_id or item.scope_seq <= position:
                    continue
                if item.scope_seq > upto:
                    more = False
                    break
                position, moved = item.scope_seq, True
                kept = verified(book, item, org_id=org_id, scope_id=scope_id, task_id=task_id, kinds=kinds)
                if kept is not None:
                    events.append(kept)
            if not more or not moved:
                break
    except (HubRefusal, HubTransportError, ResponseInvalid) as failed:
        context.log.write(f"runner.queries refetch_failed scope={scope_id} error={type(failed).__name__}\n")
        context.log.flush()
        raise (HUB_INVALID if isinstance(failed, ResponseInvalid) else HUB_UNAVAILABLE) from None
    return events


async def latest_name(context: Any, *, org_id: str, wg_id: str, task_id: str, kind: str) -> str | None:
    """The title (`task.meta`) or agent name (`task.agent_name`) of a wiped task from the hub, chosen and checked as
    `sessions.profiles` does with a kept event; None for a task without a mark or without such an event. The mark names
    the position of the event the device kept (`title_seq`, `agent_name_seq`): one request for exactly that event; no
    request when the device kept none; the whole scope up to the mark for one kept without its position (0)."""
    sync = runtime(context)
    if sync is None:
        return None
    async with store_session(reader(context.pool)) as conn:
        mark_of = await marked(conn, wg_id, task_id)
    seq = None if mark_of is None else mark_of.title_seq if kind == TITLE else mark_of.agent_name_seq
    if mark_of is None or seq is None:
        return None
    position, upto, limit = (0, mark_of.upto_seq, PAGE_LIMIT) if seq == 0 else (seq - 1, seq, 1)
    found = await _pull(
        context,
        sync,
        org_id=org_id,
        scope_id=wg_id,
        task_id=task_id,
        kinds=(kind,),
        position=position,
        upto=upto,
        limit=limit,
    )
    if not found:
        return None
    if kind == AGENT_NAME:
        newest = max(found, key=lambda row: row.scope_seq)
    else:
        newest = max(found, key=lambda row: (row.ts, row.event_id))
    async with store_session(reader(context.pool)) as conn:
        body = await projection.open_body(conn, sync.storage_key, newest)
    return profiles.agent_name_of(body) if kind == AGENT_NAME else profiles.name_of(kind, body)
