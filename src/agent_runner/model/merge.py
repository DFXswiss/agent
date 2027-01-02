"""Merging of the usage deltas of a session (ADR-086 section 3; 05-runner.md section 10.4).

The guest gateway journals one `usage` record per model request, and each became one outbox item `usage`. The items
of a session are now merged over `WINDOW_S` (10 s) into one: the store keeps one row per session in
`runner.usage_pending` (`item` = the merged outbox body, `first_wall` = device wall clock of its first delta; counts
only, no content) inside the journal page's transaction, so a merged delta is never lost and never counted twice.

- `add(conn, env, item)`: merges `item` into the session's row - the seven `delta` counters are added (capped at the
  largest contract count), every other field is the newest one, exactly what the hub keeps when it applies the items
  one by one ("latest reported values") - and writes the outbox item at once when the first delta is `WINDOW_S` old.
  Only deltas of the same billing key merge: the hub charges an item under its `model` and `access_origin` (KOR-31,
  12-billing.md section 4), books it to the person in its `triggered_by` (KOR-46) and to the subscription in its
  `subscription_id` (ADR-103; `subscription_unknown` says that it is not known), prices it with the price list in
  force at its `at` and books it on the UTC day of its `at` (`hub.charge_daily`), so a delta whose `model`,
  `access_origin`, `triggered_by`, `subscription_id`, `subscription_unknown` or UTC day of `at` differs from the
  pending row's writes that row out first and starts a new one (a delta or row without `at` has no day and
  merges with either). `at` (the time of the request)
  is the newest merged request's time (a request without a valid time keeps the one before) - the time of the last
  request the item bills, never more than `WINDOW_S` after its first one and
  never on another UTC day. The runner does not know the hub's price list versions (the device state says only
  whether one is in force, `billing.active`), so it cannot split at a price list change; a version whose
  `valid_from` falls inside a window prices at most the `WINDOW_S` of requests before it with the newer list.
  Whether a subscription was its owner's own is decided by its use at the time of each request, which its owner may
  change within a window. So where the hub charges by that (`model.usage`), an item keeps the requests it adds up in
  `parts`, each with its `at` and `delta`; it holds at most `MAX_PARTS` of them, only deltas that both have them merge,
  and a single one is written without. A row that was merged for a hub that took them is written without them once
  the device state says that the hub does not, for example after a way back of the hub: it judges the item by its `at`.
  An item that was already written then is refused as a whole; the pusher reports it once more without them
  (`sync.resync.as_before`).
  The prompt cache measurement of the requests (`cache`, `model.usage.cache_row`) merges with them: the rows of both
  sides, those of equal `CACHE_KEY` added up (capped as the deltas), in the order they first occurred; a side without
  rows adds none. It is no part of the billing key, and it never holds a row back: the most rows are the combinations
  of the key's values. A row that was merged for a hub that took them is written without them once the device state
  says that the hub does not. For an item that was already written the pusher names the need `cache`: such a hub
  refuses the whole push, and the item goes without them and with its `parts` (`sync.push`), and without those only
  when the hub refuses that form as well.
- `flush(conn, env, every=False)`: writes the outbox items of the rows whose first delta is `WINDOW_S` old or whose
  session has ended (`stopped`, `failed`, or no longer known), all rows with `every` - each that no journal page holds
  at that moment (below). The daemon task `usage_merge`
  runs it every `TICK_S`; rows left by a stopped daemon are written by the next one.

Both take the outbox's transaction lock before a row lock (the lock order of `sessions.records`), or last in a
transaction that writes its outbox items at its end (`sync.outbox.order_lock`, HOT-40). In such a transaction - the
journal page and the daemon task both run in one - the outbox lock no longer orders the row locks: a journal page
locks the rows of the sessions in the order of its records (on 2026-12-03 one VM carried about 20 sessions, so one
page touched many rows), `flush` locked the due rows in the order of their first delta, and the two waited for each
other (`DeadlockDetected` of the journal reader and of `usage_merge`). `flush` therefore never waits for a row: it
passes over a row a journal page holds (`SKIP LOCKED`) and writes it at its next tick, one second later; a row is
due again then and nothing is lost. The totals the hub
counts are unchanged; only the number of items falls (one per session and 10 s instead of one per request). The
platform budget adds the cost of the pending rows (`model.uncounted`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.model import served
from agent_runner.model.gateways import running_service
from agent_runner.sessions.journal import MAX_COUNT
from agent_runner.sessions.records import FINAL
from agent_runner.sync.outbox import order_lock

WINDOW_S = 10.0
TICK_S = 1.0
MAX_PARTS = 100
"""The most `parts` of one item (`contracts/outbox/objects.json`)."""


KEY = ("model", "access_origin", "triggered_by", "subscription_id", "subscription_unknown")


CACHE_KEY = ("gap", "subscription_changed", "cache_ttl")
"""What names a row of `cache`: every other field of it is a counter."""


def _key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    """The billing key besides the session and the day: deltas merge only within one `KEY`."""
    return tuple(item.get(name) for name in KEY)


def _day(item: Mapping[str, Any]) -> str | None:
    """The UTC day of the item's `at` (`YYYY-MM-DD`, the runner writes `at` in UTC), None without one."""
    at = item.get("at")
    return at[:10] if isinstance(at, str) else None


def mergeable(row: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    """Whether `item` may merge into the pending `row` (module docstring: same billing key and UTC day, and room for its
    `parts`)."""
    if ("parts" in row) != ("parts" in item) or len(row.get("parts", ())) >= MAX_PARTS:
        return False
    days = (_day(row), _day(item))
    return _key(row) == _key(item) and (None in days or days[0] == days[1])


def _measured(*sides: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows of `cache` of the items `sides`, those of equal `CACHE_KEY` added up (module docstring)."""
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in (row for side in sides for row in side.get("cache", ())):
        key = tuple(row[name] for name in CACHE_KEY)
        kept = rows.get(key)
        if kept is None:
            rows[key] = dict(row)
            continue
        for name, value in row.items():
            if name not in CACHE_KEY:
                kept[name] = min(int(kept.get(name, 0)) + int(value), MAX_COUNT)
    return list(rows.values())


def merged(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """`new` with the deltas of `old` added (module docstring)."""
    delta = {name: min(int(old["delta"].get(name, 0)) + int(value), MAX_COUNT) for name, value in new["delta"].items()}
    kept = {"at": old["at"]} if "at" in old and "at" not in new else {}  # a request without a valid time keeps the last
    parts = {"parts": [*old["parts"], *new["parts"]]} if "parts" in old and "parts" in new else {}
    cache = {"cache": _measured(old, new)} if "cache" in old or "cache" in new else {}
    return {**new, **kept, **parts, **cache, "delta": delta}


def _written(env: Any, item: Mapping[str, Any]) -> dict[str, Any]:
    """The outbox body of a pending `item`: one request needs no `parts`, and a hub that says it does not take them
    gets none; likewise a hub that says it does not take `cache` gets none. Before the first device state of this
    process nobody knows: they stay."""
    desired = getattr(env, "desired", None)
    keeps = len(item.get("parts", ())) > 1 and (desired is None or served.takes_parts(desired))
    left = {"parts"} - ({"parts"} if keeps else set())
    if desired is not None and not served.takes_cache(desired):
        left.add("cache")
    return {name: value for name, value in item.items() if name not in left}


async def _lock(conn: AsyncConnection[Any]) -> None:
    await order_lock(conn)


async def add(conn: AsyncConnection[Any], env: Any, item: Mapping[str, Any]) -> None:
    await _lock(conn)
    session_id = item["session_id"]
    now = float(env.wall())
    cur = await conn.execute(
        "SELECT item, first_wall FROM runner.usage_pending WHERE session_id = %s FOR UPDATE", (session_id,)
    )
    row = await cur.fetchone()
    if row is not None and not mergeable(row[0], item):
        # another model, access or day, or no room for its parts: the pending item is complete
        await env.outbox.enqueue(conn, "usage", _written(env, row[0]))
        row = None
    body, first = (dict(item), now) if row is None else (merged(row[0], item), float(row[1]))
    if now - first >= WINDOW_S:
        await env.outbox.enqueue(conn, "usage", _written(env, body))
        await conn.execute("DELETE FROM runner.usage_pending WHERE session_id = %s", (session_id,))
        return
    await conn.execute(
        "INSERT INTO runner.usage_pending (session_id, item, first_wall) VALUES (%s, %s, %s)"
        " ON CONFLICT (session_id) DO UPDATE SET item = EXCLUDED.item, first_wall = EXCLUDED.first_wall",
        (session_id, Jsonb(body), first),
    )


async def flush(conn: AsyncConnection[Any], env: Any, every: bool = False) -> int:
    """Write the due rows as outbox items (module docstring); returns their number."""
    await _lock(conn)
    cur = await conn.execute(
        "SELECT p.session_id::text, p.item FROM runner.usage_pending p"
        " LEFT JOIN runner.session s ON s.id = p.session_id"
        " WHERE %s OR p.first_wall <= %s OR s.id IS NULL OR s.state = ANY(%s)"
        " ORDER BY p.first_wall, p.session_id FOR UPDATE OF p SKIP LOCKED",
        (every, float(env.wall()) - WINDOW_S, sorted(FINAL)),
    )
    rows = await cur.fetchall()
    for session_id, body in rows:
        await env.outbox.enqueue(conn, "usage", _written(env, body))
        await conn.execute("DELETE FROM runner.usage_pending WHERE session_id = %s", (session_id,))
    return len(rows)


async def tick(context: Any) -> None:
    service = running_service(context)
    if service is None:
        return
    async with service.env.transaction() as conn:
        await flush(conn, service.env)


async def run(context: Any) -> None:
    while not context.stopping.is_set():
        try:
            await tick(context)
        except Exception as exc:
            context.log.write(f"runner.model usage_merge_failed error={type(exc).__name__}\n")
            context.log.flush()
        await context.host.sleep(TICK_S)
