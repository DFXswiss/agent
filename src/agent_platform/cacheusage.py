"""The prompt cache measurement the hub keeps (contract change CACHE-LIFETIME): how the model provider's prompt cache
behaved after pauses of different length, with and without a change of the subscription, for each cache lifetime the
requests asked for.

- `session cache --session <session>`: `GET /v1/sessions/{session}/cache` as the hub sends it, for everybody who may
  read the session's task.
- `subscriptions cache --org <org> [--since <time>] [--until <time>]`: `GET /v1/orgs/{org}/usage/cache` as the hub
  sends it, for the members of the organization. The span is at most `SPAN` long. Without `--since` it begins `SPAN`
  before its end; without `--until` it ends now - the tool's now without `--since`, so the span is never longer than
  the hub takes, and the hub's with it.

Every row names `gap` (the time from the sending of the session's previous accepted request of the same model to the
sending of this one: `first`, `lt5m`, `5m_60m`, `gt60m`), `subscription_changed` (whether another subscription record
served the request than that one; null: not known) and `cache_ttl` (the cache lifetime the request asked for: `none`,
`5m`, `1h`, `mixed`), a row of an organization its `model_id` as well, and the counts of `COUNTS`: the requests of these
classes, the tokens they read from the cache, the tokens they wrote to it, and of those the ones the provider reported
per lifetime. Every figure is the hub's; the tool sums nothing. The rows are a measurement beside the billing and count
only the requests the guest's gateway classified.

An answer of another session or organization, without a list of rows, or with a row that lacks a class or a count is
`response_invalid`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.optimize import iso, now, parse_time

GAPS = ("first", "lt5m", "5m_60m", "gt60m")
LIFETIMES = ("none", "5m", "1h", "mixed")
COUNTS = ("requests", "cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
SPAN = timedelta(days=7)
"""The longest span the hub answers."""


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _rows(answer: dict[str, Any], *, model: bool) -> list[dict[str, Any]]:
    """The rows of an answer in the form the tool reads (module docstring), else `response_invalid`."""
    rows = answer.get("rows")
    if not isinstance(rows, list):
        raise unverified("response_invalid")
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("gap") not in GAPS
            or row.get("cache_ttl") not in LIFETIMES
            or not isinstance(row.get("subscription_changed", ""), bool | None)
            or not all(_count(row.get(name)) for name in COUNTS)
            or (model and not isinstance(row.get("model_id", 0), str | None))
        ):
            raise unverified("response_invalid")
    return rows


def session_cache(account: Account, session: str) -> dict[str, Any]:
    """`session cache` (module docstring)."""
    session = uuid_argument(session)
    answer = account.call("GET", f"/v1/sessions/{segment(session)}/cache")
    if answer.get("session_id") != session:
        raise unverified("response_invalid")
    return {"session_id": session, "rows": _rows(answer, model=False)}


def span(since: str | None, until: str | None) -> dict[str, str]:
    """The query of a span (module docstring; `invalid_argument` with `period_invalid` for one that ends before it
    begins, is longer than `SPAN` or would begin before the first time there is)."""
    if since is not None and until is None:
        return {"since": iso(parse_time(since))}
    ends = now() if until is None else parse_time(until)
    try:
        begins = ends - SPAN if since is None else parse_time(since)
    except OverflowError:
        raise PlatformError("invalid_argument", reason="period_invalid") from None
    if not timedelta(0) < ends - begins <= SPAN:
        raise PlatformError("invalid_argument", reason="period_invalid")
    return {"since": iso(begins), "until": iso(ends)}


def org_cache(account: Account, org: str, since: str | None, until: str | None) -> dict[str, Any]:
    """`subscriptions cache` (module docstring)."""
    org = uuid_argument(org)
    query = span(since, until)
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/usage/cache?{urlencode(query)}")
    if (
        answer.get("org_id") != org
        or not isinstance(answer.get("since"), str)
        or not isinstance(answer.get("until"), str)
        or not isinstance(answer.get("complete"), bool)
    ):
        raise unverified("response_invalid")
    return {
        "org_id": org,
        "since": answer["since"],
        "until": answer["until"],
        "complete": answer["complete"],
        "rows": _rows(answer, model=True),
    }


def _session(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return session_cache(account, args.session)


def _org(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return org_cache(account, args.org, args.since, args.until)


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "cache",
        _session,
        "the prompt cache of a session as measured: cache reads and writes per pause since the request before,"
        " change of the subscription and cache lifetime",
        example="agent-platform session cache --session <session_id>",
        words=(
            "cache prompt-cache cache-lesen cache-schreiben lebensdauer pause abo-wechsel messung"
            " prompt cache read write lifetime ttl gap pause subscription change measurement"
        ),
        then="agent-platform session show --session <session_id>",
    )
    sub.add_argument("--session", required=True)
    group = tree.group("subscriptions", "subscriptions logged in on a platform device")
    sub = tree.command(
        group,
        "cache",
        _org,
        "the prompt cache of a workspace's sessions as measured over up to 7 days: cache reads and writes per model,"
        " pause since the request before, change of the subscription and cache lifetime",
        example="agent-platform subscriptions cache --org <org_id>",
        words=(
            "cache prompt-cache cache-lesen cache-schreiben lebensdauer pause abo-wechsel messung workspace"
            " prompt cache read write lifetime ttl gap pause subscription change measurement workspace"
        ),
        then="agent-platform session cache --session <session_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--since", help="the start, ISO-8601 with a time zone (default: 7 days before the end)")
    sub.add_argument("--until", help="the end, ISO-8601 with a time zone (default now)")
