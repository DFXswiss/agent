"""The prompt cache measurement of every session (`hub.cache_usage`, hub migration `20270102104500_cache_usage`,
contract change CACHE-LIFETIME), and the two answers read from it.

**Recording.** The guest gateway classifies every model request its provider accepted: the cache lifetime the request
asked for, the time since the session's previous accepted request, and whether another subscription record served it
than the one before. The runner carries these classes on the `usage` item (`cache`, only to a hub that announces
`subscriptions.usage_cache`). Every row of an item adds its counts to the row of the session, the full UTC hour of the
item's request time (`at`, never after the receive time), its model (the item's, else the session's, the model of
`hub.token_usage`), its gap, its change and its lifetime (`rows_of`, `add`). `changed` is the text of the item's
`subscription_changed`: `yes`, `no`, or `unknown` for null. An item without `cache` - an older runner, an agent program
whose requests the gateway does not classify - adds nothing. The rows are a measurement beside the billing: no charge,
limit or counter reads them, and the item's other counters are written as before.

The rule is one for every subscription kind (KONZEPT E-100): a row names no kind of record and no record, and no kind
decides whether a row is written.

**The answers.** `of_session`: the sums of one session per gap, change and lifetime, over the rows of the primary
key's prefix. `of_org`: the sums of an organization's sessions over a span of at most `SPAN_DAYS` days per model, gap,
change and lifetime, over the rows of the index `cache_usage_org`. Each is one statement that reads one bounded range
and sums in the database; a row of the table is one session's hour, so a span holds few rows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
COUNTS = ("requests", "cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
"""The counts of a row, the fields of a row of the item's `cache`."""
KEY = ("session_id", "slot", "model_id", "gap", "changed", "ttl")
CHANGED = {True: "yes", False: "no", None: "unknown"}
"""The stored text of an item's `subscription_changed`."""
_SHOWN = {text: value for value, text in CHANGED.items()}
SPAN_DAYS = 7
"""The longest span of `of_org`."""
ORG_ROWS_MAX = 2000
"""The rows of one answer of `of_org`: 48 classes per model; an answer that would hold more says so (`complete`)."""
_ADD = ", ".join(f"{name} = hub.cache_usage.{name} + EXCLUDED.{name}" for name in COUNTS)
UPSERT = (
    f"INSERT INTO hub.cache_usage ({', '.join(KEY)}, org_id, task_id, {', '.join(COUNTS)})"
    " SELECT * FROM unnest(%s::uuid[], %s::timestamptz[], %s::text[], %s::text[], %s::text[], %s::text[],"
    f" %s::uuid[], %s::uuid[], {', '.join(['%s::bigint[]'] * len(COUNTS))})"
    f" ON CONFLICT ({', '.join(KEY)}) DO UPDATE SET {_ADD}"
)
"""Every row of a push in one statement, in the order of the arrays (`add`)."""
_SUMS = ", ".join(f"sum({name})::bigint" for name in COUNTS)
SESSION = f"SELECT gap, changed, ttl, {_SUMS} FROM hub.cache_usage WHERE session_id = %s GROUP BY 1, 2, 3"
"""The sums of one session, by the prefix of the primary key: at most 48 rows."""
ORG = (
    f"SELECT model_id, gap, changed, ttl, {_SUMS} FROM hub.cache_usage"
    " WHERE org_id = %s AND slot >= %s AND slot < %s GROUP BY 1, 2, 3, 4"
    ' ORDER BY model_id COLLATE "C", gap COLLATE "C", changed COLLATE "C", ttl COLLATE "C" LIMIT %s'
)
"""The sums of an organization's sessions over a span, by the index `cache_usage_org`, in the order of their texts as
bytes, the order `of_session` gives its rows."""

Key = tuple[UUID, datetime, str, str, str, str, UUID, UUID]
"""The session, hour, model, gap, change and lifetime of a row of `hub.cache_usage`, then its organization and task,
which follow from the session."""


def hour_of(at: datetime) -> datetime:
    """The start of the full UTC hour of `at`."""
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def rows_of(
    *, at: datetime, session: UUID, org: UUID, task: UUID, model: str, measured: Sequence[Any] | None
) -> list[tuple[Key, list[int]]]:
    """The rows the `cache` of a `usage` item adds to and their counts (`COUNTS`) for `add` (module docstring); none
    for an item without it."""
    slot = hour_of(at)
    return [
        (
            (session, slot, model, row.gap, CHANGED[row.subscription_changed], row.cache_ttl, org, task),
            [getattr(row, name) for name in COUNTS],
        )
        for row in measured or ()
    ]


def add(connection: Connection, rows: Mapping[Key, Sequence[int]]) -> None:
    """Add the counts (`COUNTS`) to their rows in one statement, in the order of their keys (ADR-1191); no answer is
    read, and nothing is sent without a row."""
    if not rows:
        return
    ordered = sorted(rows.items())
    keys = [[key[place] for key, _counts in ordered] for place in range(8)]
    counts = [[found[place] for _key, found in ordered] for place in range(len(COUNTS))]
    connection.execute(UPSERT, (*keys, *counts))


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


def _order(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (row["gap"], CHANGED[row["subscription_changed"]], row["cache_ttl"])


def _moment(text: str, name: str) -> datetime:
    """A time of a query in the form of the contract (`400 request_invalid` with its pointer otherwise)."""
    try:
        return parse_time(text)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None


def asked(since: str | None, until: str | None, now: datetime) -> tuple[datetime, datetime]:
    """The span of a request of `of_org`: `since` is required, `until` is `now` without one, and the span ends after it
    begins and is at most `SPAN_DAYS` days long (`400 request_invalid` with the pointer of a missing or malformed
    value, and `/since` for a span outside the bound)."""
    if since is None:
        raise HubError("request_invalid", detail={"pointers": ["/since"]})
    begins = _moment(since, "since")
    ends = now if until is None else _moment(until, "until")
    if not begins < ends <= begins + timedelta(days=SPAN_DAYS):
        raise HubError("request_invalid", detail={"pointers": ["/since"]})
    return begins, ends


def of_org(connection: Connection, org: UUID, since: datetime, until: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/usage/cache` (module docstring) for a span `asked` admits: the rows of the
    hours that begin in it, by model, gap, change and lifetime. `since` is the full hour the span begins in, as the
    rows are stored. `complete` is false when more than `ORG_ROWS_MAX` rows exist; the answer then holds the first."""
    first = hour_of(since)
    rows = connection.execute(ORG, (org, first, until, ORG_ROWS_MAX + 1)).fetchall()
    return {
        "org_id": str(org),
        "since": format_time(first),
        "until": format_time(until),
        "complete": len(rows) <= ORG_ROWS_MAX,
        "rows": [{"model_id": row[0] or None, **_shown(row[1:])} for row in rows[:ORG_ROWS_MAX]],
    }
