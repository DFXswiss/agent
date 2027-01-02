"""The prompt cache measurement as stored sums (`hub.cache_usage_session` and `hub.cache_usage_org_hour`, hub migration
`20270102104500_cache_usage`, contract change CACHE-LIFETIME), and the two answers read from them.

**Recording.** The guest gateway classifies every model request its provider accepted: the cache lifetime the request
asked for, the time since the session's previous accepted request of the same model, and whether another subscription
record served it than that one. The runner carries these classes on the `usage` item (`cache`, only to a hub that
announces `subscriptions.usage_cache`). Every row of an item adds its counts to two stored sums (`rows_of`, `add`): that
of its session per gap, change and lifetime, and that of its organization per full UTC hour of the item's request time
(`at`, never after the receive time), model (the item's, else the session's, the model of `hub.token_usage`), gap,
change and lifetime. `changed` is the text of the item's `subscription_changed`: `yes`, `no`, or `unknown` for null. An
item without `cache` - an older runner or guest, requests the gateway did not classify - adds nothing. The rows are a
measurement beside the billing: no charge, limit or counter reads them, and the item's other counters are written as
before.

A push writes one statement per table for all its rows, in the order of their keys and the tables always in the same
order, at the end of its transaction. Pushes of one organization meet at the rows of the hour: one waits until the other
has committed, and two never wait for each other at once (ADR-5789 section 3).

The rule is one for every subscription kind (KONZEPT E-100): a row names no kind of record and no record, and no kind
decides whether a row is written.

**The answers.** No read grows with the data (rule E-87). `of_session`: the stored sums of one session, at most the 48
combinations of gap, change and lifetime (`SESSION`), by the prefix of the primary key and without adding anything up.
`of_org`: the sums of an organization over a span of at most seven days (`SPAN`) per model, gap, change and lifetime. It
adds up the stored hours of the span, which the number of sessions does not change: at most 169 hours (a span that
begins within an hour reads that hour whole) times 48 classes of each model, and never more than `ORG_READ_MAX` rows,
whatever model names a device sends. It walks the primary key backwards from the newest hour and ends at the bound, so a
span with many more rows costs the same (`IN_ORDER`).

**The counts are exact.** An item adds at most 2^53 - 1 to a count, but nothing bounds how many items a device sends.
The columns are `numeric`, so a sum never leaves its type: no measurement fails the push it stands in, with the charges
of its items. Both answers name the sums as they are stored (`contracts/common.json#/$defs/total`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions.usagedays import hour_of

Connection = psycopg.Connection[Any]
COUNTS = ("requests", "cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
"""The counts of a row, the fields of a row of the item's `cache`."""
CLASSES = ("gap", "changed", "ttl")
SESSION_KEY = ("session_id", *CLASSES)
ORG_KEY = ("org_id", "slot", "model_id", *CLASSES)
CHANGED = {True: "yes", False: "no", None: "unknown"}
"""The stored text of an item's `subscription_changed`."""
_SHOWN = {text: value for value, text in CHANGED.items()}
SPAN = timedelta(days=7)
"""The longest span of `of_org`, which its route asks of `agent_hub.analysis.reads.period`."""
ORG_ROWS_MAX = 2000
"""The rows of one answer of `of_org`: 48 classes per model; an answer that would hold more says so (`complete`)."""
ORG_READ_MAX = 169 * 48 * 10
"""The stored rows `of_org` adds up at most, 81,120: the hours a span touches times the classes times ten models that
each have every class in every hour. A span that holds more is answered from its newest hours and says so."""


def _upsert(table: str, key: Sequence[str], types: Sequence[str]) -> str:
    """Every row of a push for one table in one statement, in the order of the arrays (`add`)."""
    arrays = ", ".join(f"%s::{name}[]" for name in (*types, *["numeric"] * len(COUNTS)))
    added = ", ".join(f"{name} = {table}.{name} + EXCLUDED.{name}" for name in COUNTS)
    return (
        f"INSERT INTO {table} ({', '.join((*key, *COUNTS))}) SELECT * FROM unnest({arrays})"
        f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET {added}"
    )


UPSERT_SESSION = _upsert("hub.cache_usage_session", SESSION_KEY, ("uuid", "text", "text", "text"))
UPSERT_ORG = _upsert("hub.cache_usage_org_hour", ORG_KEY, ("uuid", "timestamptz", "text", "text", "text", "text"))
SESSION = f"SELECT gap, changed, ttl, {', '.join(COUNTS)} FROM hub.cache_usage_session WHERE session_id = %s"
"""The sums of one session by the prefix of the primary key: at most 48 rows."""
_SUMS = ", ".join(f"sum({name})" for name in COUNTS)
_NEWEST = "ORDER BY slot DESC, model_id DESC, gap DESC, changed DESC, ttl DESC"
ORG = (
    f"WITH read AS MATERIALIZED (SELECT row_number() OVER ({_NEWEST}) AS place, model_id, gap, changed, ttl,"
    f" {', '.join(COUNTS)} FROM hub.cache_usage_org_hour WHERE org_id = %s AND slot >= %s AND slot < %s"
    f" {_NEWEST} LIMIT %s)"
    f" SELECT (SELECT count(*) FROM read), model_id, gap, changed, ttl, {_SUMS}"
    " FROM read WHERE place <= %s GROUP BY 2, 3, 4, 5"
    ' ORDER BY model_id COLLATE "C", gap COLLATE "C", changed COLLATE "C", ttl COLLATE "C" LIMIT %s'
)
"""The sums of an organization over a span: of its stored rows the newest `ORG_READ_MAX`, by the primary key read
backwards, added up over the hours, in the order of their texts as bytes, the order `of_session` gives its rows. One
more row is read and never added up: the first column, the number of rows read, says by it that the span holds more."""
IN_ORDER = "SET LOCAL enable_seqscan = off; SET LOCAL enable_bitmapscan = off"
"""Run before `ORG` in its transaction (as `agent_hub.consumption.figures` does): the planner else reads and sorts every
stored row of the span to find the newest ones, which grows with the model names devices send."""

SessionKey = tuple[UUID, str, str, str]
"""The key of a row of `hub.cache_usage_session` (`SESSION_KEY`)."""
OrgKey = tuple[UUID, datetime, str, str, str, str]
"""The key of a row of `hub.cache_usage_org_hour` (`ORG_KEY`)."""
Row = tuple[SessionKey, OrgKey, tuple[int, ...]]
"""A row of an item's `cache`: the two stored sums it adds to, and its counts (`COUNTS`)."""


def rows_of(*, at: datetime, session: UUID, org: UUID, model: str, measured: Iterable[Any] | None) -> tuple[Row, ...]:
    """The rows of the `cache` of a `usage` item for `add` (module docstring); none for an item without it."""
    slot = hour_of(at)
    found: list[Row] = []
    for row in measured or ():
        classes = (row.gap, CHANGED[row.subscription_changed], row.cache_ttl)
        counts = tuple(getattr(row, name) for name in COUNTS)
        found.append(((session, *classes), (org, slot, model, *classes), counts))
    return tuple(found)


def _summed[Key](rows: Iterable[tuple[Key, tuple[int, ...]]]) -> dict[Key, tuple[int, ...]]:
    """The counts of equal keys added up: a statement may name a row only once."""
    sums: dict[Key, tuple[int, ...]] = {}
    for key, counts in rows:
        held = sums.get(key)
        sums[key] = counts if held is None else tuple(old + new for old, new in zip(held, counts, strict=True))
    return sums


def _arrays(sums: dict[Any, tuple[int, ...]]) -> tuple[list[Any], ...]:
    """The columns of the sums in the order of their keys, the parameters of an upsert."""
    return tuple(list(column) for column in zip(*((*key, *sums[key]) for key in sorted(sums)), strict=True))


def add(connection: Connection, rows: Sequence[Row]) -> None:
    """Add the rows of a push to the sums of their sessions, then to those of their organizations, each in one
    statement and in the order of its keys (ADR-1191); no answer is read, and nothing is sent without a row."""
    if not rows:
        return
    connection.execute(UPSERT_SESSION, _arrays(_summed((session, counts) for session, _org, counts in rows)))
    connection.execute(UPSERT_ORG, _arrays(_summed((org, counts) for _session, org, counts in rows)))


def _shown(row: Sequence[Any]) -> dict[str, Any]:
    """A row of sums after its gap, change and lifetime, as the answers name it."""
    gap, changed, ttl, *counts = row
    return {
        "gap": gap,
        "subscription_changed": _SHOWN[changed],
        "cache_ttl": ttl,
        **{name: int(count) for name, count in zip(COUNTS, counts, strict=True)},
    }


def of_session(connection: Connection, session: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/sessions/{session}/cache` (module docstring): the session's rows by gap, change and
    lifetime, in the order of these."""
    rows = connection.execute(SESSION, (session,)).fetchall()
    return {"session_id": str(session), "rows": sorted(map(_shown, rows), key=_order)}


def _order(row: dict[str, Any]) -> tuple[str, str, str]:
    return (row["gap"], CHANGED[row["subscription_changed"]], row["cache_ttl"])


def org_values(org: UUID | str, first: datetime, until: datetime) -> tuple[Any, ...]:
    """The parameters of `ORG`."""
    return (org, first, until, ORG_READ_MAX + 1, ORG_READ_MAX, ORG_ROWS_MAX + 1)


def of_org(connection: Connection, org: UUID, since: datetime, until: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/usage/cache` (module docstring) for a span of at most `SPAN`: the rows of the
    hours that begin in it, by model, gap, change and lifetime. `since` is the full hour the span begins in, as the
    rows are stored. `complete` is false when a bound cut the answer: more than `ORG_ROWS_MAX` rows, of which it holds
    the first, or more than `ORG_READ_MAX` stored rows in the span, of which it adds up the newest."""
    first = hour_of(since)
    connection.execute(IN_ORDER, prepare=False)
    rows = connection.execute(ORG, org_values(org, first, until)).fetchall()
    read = rows[0][0] if rows else 0
    return {
        "org_id": str(org),
        "since": format_time(first),
        "until": format_time(until),
        "complete": len(rows) <= ORG_ROWS_MAX and read <= ORG_READ_MAX,
        "rows": [{"model_id": row[1] or None, **_shown(row[2:])} for row in rows[:ORG_ROWS_MAX]],
    }
