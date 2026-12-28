"""`subscriptions hours`: the token use per hour (SUB-HOURS; twin of `web/src/core/subscriptions/hours.ts` and the bar
chart "Token use per hour" of "My subscriptions").

`subscriptions hours [--range 1h|5h|24h|7d|30d|90d] [--minute 0..55]` reads `GET /v1/me/subscriptions/usage/hours` for
the span the web reads with the same range: from the start of the hour that holds now minus the range (the ranges of
the chart "net free", `subsummary.RANGES`) up to now. `--minute` is the minute after the full UTC hour at which the
hours begin; by default the one of the local time zone (30 at UTC+05:30), so the hours are those of the local clock,
as the web takes them from the viewer's. The hub sums the hours - the tokens of the subscriptions "My subscriptions"
lists, as `subscriptions usage` shows them (ADR-896): every use of the own subscriptions, the use of the workspace's
subscriptions by the sessions of the user's organizations, and the user's own use of other owners' subscriptions - and
lists every hour, also one without use, and `lines`: the same tokens per line of the chart (`category` `workspace` or
`view`, the lines of `subscriptions summary`, and `other`, the user's own use of subscriptions the page does not list;
`provider`, the provider family of the line's subscriptions, SUB-HOURS-PROVIDER: a category has one line per provider),
one value per hour, in the hub's order. The answer is the hub's with the range, `total` (the sum of the hours) and per
line its `total`; an older hub sends no lines (none are given) or names `claude` on each, which is given as sent. A
malformed answer of the hub is `response_invalid`.

`subscriptions workspace-hours --org <org> [--range] [--minute]` (WS-HOURS, ADR-896 section 8; twin of
`web/src/core/subscriptions/workspace-hours.ts` and the chart of a workspace on "My subscriptions") reads `GET
/v1/orgs/{org}/usage/hours` for the same span: per hour the tokens of every session of the organization on any access,
the hub's `total`, `people` (one line per person, the largest first), `categories` (one line per access kind) and
`people_rest` / `categories_rest` (the hub's sum of the lines after the first three of a split with more than four,
else null) - all figures the hub's, checked and given as they are. Any active member may read it; for anybody else, and
while the hub has the feature `workspace_usage` off, the hub answers `404 not_found`.

The hub makes both answers after the request (SUB-HOURS-ORDER): the tool asks again with the order it got until the
figures are there (`subsummary.ordered`), else `hub_refused` (`hours_waiting`). While the hub still sums hours of the
span (`prepared` false, SUB-HOURS-PREPARED), tokens may be missing: the answer then has a `note` that says so.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.inbox import now_ms
from agent_platform.modelaccess import parsed_time
from agent_platform.subsummary import DEFAULT_RANGE, RANGES, ordered
from agent_runner.crypto.encoding import format_time

HOUR_MS = 3_600_000
MINUTES = range(0, 60, 5)
"""The minutes an hour can begin with: the hub's slots of five minutes."""
CATEGORIES = ("workspace", "view", "other")
"""The lines of the answer (ADR-896): the categories of "My subscriptions" and the user's use of the others."""
ACCESS = ("pool", "shared", "own_subscription", "own_key", "platform", "unknown")
"""The access kinds of the workspace's answer (`agent_hub.subscriptions.tokens.ACCESS`, ADR-896 section 8)."""
REST_LEAST = 2
"""The fewest lines a sum of further lines stands for (`people_rest`, `categories_rest`)."""
UNPREPARED = "the hub still sums hours of this span: tokens of older hours may be missing in every figure"
"""`note` of both commands while the hub's answer has `prepared` false (SUB-HOURS-PREPARED)."""


def _read(account: Account, route: str, query: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The hub's answer with its figures, and the `note` of one that lacks hours; an older hub sends no `prepared`, and
    its figures miss nothing."""
    answer = ordered(account, route, query, waiting="hours_waiting")
    prepared = answer.get("prepared", True)
    if not isinstance(prepared, bool):
        raise unverified("response_invalid")
    return answer, {} if prepared else {"note": UNPREPARED}


def local_minute(now: int) -> int:
    """The minute after the full UTC hour at which the hours of the local time zone begin at `now` (Unix ms)."""
    minutes = time.localtime(now / 1000).tm_gmtoff // 60
    return round(((-minutes) % 60) / 5) * 5 % 60


def hour_start(at: int, minute: int) -> int:
    """The start of the hour that holds `at` (Unix ms) for hours that begin `minute` minutes after the full UTC hour."""
    shift = minute * 60_000
    return (at - shift) // HOUR_MS * HOUR_MS + shift


def _text(ms: int) -> str:
    return format_time(datetime.fromtimestamp(ms / 1000, UTC))


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise unverified("response_invalid")
    return value


def _hour(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or parsed_time(value.get("start")) is None:
        raise unverified("response_invalid")
    return {"start": value["start"], "tokens": _count(value.get("tokens"))}


def _line(value: object, hours: int) -> dict[str, Any]:
    """A line of the answer with its `total`: a known category, a provider and one count per hour."""
    if (
        not isinstance(value, dict)
        or value.get("category") not in CATEGORIES
        or not isinstance(value.get("provider"), str)
    ):
        raise unverified("response_invalid")
    listed = value.get("tokens")
    if not isinstance(listed, list) or len(listed) != hours:
        raise unverified("response_invalid")
    tokens = [_count(item) for item in listed]
    return {"category": value["category"], "provider": value["provider"], "total": sum(tokens), "tokens": tokens}


def hours(account: Account, range_id: str, minute: int | None) -> dict[str, Any]:
    """`subscriptions hours` (module docstring)."""
    shift, query = _span(range_id, minute)
    answer, note = _read(account, "/v1/me/subscriptions/usage/hours", query)
    listed = answer.get("hours")
    if not isinstance(listed, list) or any(parsed_time(answer.get(name)) is None for name in ("since", "until")):
        raise unverified("response_invalid")
    found = [_hour(item) for item in listed]
    lines = answer.get("lines", [])
    if not isinstance(lines, list):
        raise unverified("response_invalid")
    return {
        "range": range_id,
        "since": answer.get("since"),
        "until": answer.get("until"),
        "minute": shift,
        "total": sum(item["tokens"] for item in found),
        "hours": found,
        "lines": [_line(item, len(found)) for item in lines],
        **note,
    }


def _span(range_id: str, minute: int | None) -> tuple[int, dict[str, str]]:
    """The minute the hours begin at and the query of the span of `range_id` up to now (module docstring)."""
    if range_id not in RANGES:
        raise PlatformError("invalid_argument", reason="range")
    now = now_ms()
    shift = local_minute(now) if minute is None else minute
    if shift not in MINUTES:
        raise PlatformError("invalid_argument", reason="minute")
    since = hour_start(now - RANGES[range_id][0] * 1000, shift)
    return shift, {"since": _text(since), "until": _text(now), "minute": str(shift)}


def _counts(value: object, hours: int) -> list[int]:
    if not isinstance(value, list) or len(value) != hours:
        raise unverified("response_invalid")
    return [_count(item) for item in value]


def _split_line(value: object, key: str, valid: Any, hours: int) -> dict[str, Any]:
    """A line of a split of the workspace's answer: its key (`user_id`, `category`), the hub's total, one count per
    hour."""
    if not isinstance(value, dict) or not valid(value.get(key)):
        raise unverified("response_invalid")
    return {key: value[key], "total": _count(value.get("total")), "tokens": _counts(value.get("tokens"), hours)}


def _rest(value: object, hours: int) -> dict[str, Any] | None:
    """The hub's sum of the further lines of a split (at least two), or None."""
    if value is None:
        return None
    if not isinstance(value, dict) or _count(value.get("count")) < REST_LEAST:
        raise unverified("response_invalid")
    return {
        "count": value["count"],
        "total": _count(value.get("total")),
        "tokens": _counts(value.get("tokens"), hours),
    }


def _person(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _access(value: object) -> bool:
    return value in ACCESS


def workspace_hours(account: Account, org: str, range_id: str, minute: int | None) -> dict[str, Any]:
    """`subscriptions workspace-hours` (module docstring): the hub's answer for the workspace `org` as it is, checked;
    every figure and every sum is the hub's."""
    shift, query = _span(range_id, minute)
    answer, note = _read(account, f"/v1/orgs/{segment(uuid_argument(org))}/usage/hours", query)
    listed, people, kinds = answer.get("hours"), answer.get("people"), answer.get("categories")
    if (
        not isinstance(listed, list)
        or not isinstance(people, list)
        or not isinstance(kinds, list)
        or any(parsed_time(answer.get(name)) is None for name in ("since", "until"))
    ):
        raise unverified("response_invalid")
    found = [_hour(item) for item in listed]
    return {
        "org": org,
        "range": range_id,
        "since": answer["since"],
        "until": answer["until"],
        "minute": shift,
        "total": _count(answer.get("total")),
        "hours": found,
        "people": [_split_line(item, "user_id", _person, len(found)) for item in people],
        "categories": [_split_line(item, "category", _access, len(found)) for item in kinds],
        "people_rest": _rest(answer.get("people_rest"), len(found)),
        "categories_rest": _rest(answer.get("categories_rest"), len(found)),
        **note,
    }


def _hours(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return hours(account, args.range, args.minute)


def _workspace_hours(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return workspace_hours(account, args.org, args.range, args.minute)


def register(tree: Tree) -> None:
    group = tree.group("subscriptions", "Claude and ChatGPT subscriptions logged in on a platform device")
    sub = tree.command(
        group,
        "hours",
        _hours,
        'the tokens used per hour over 1, 5, 24 hours, 7, 30 or 90 days (the bar chart of "My subscriptions")',
        example="agent-platform subscriptions hours --range 24h",
        words="tokenverbrauch stunde balken diagramm abos tokens per hour hourly bar chart usage subscriptions",
    )
    sub.add_argument("--range", default=DEFAULT_RANGE, help="1h, 5h, 24h (default), 7d, 30d or 90d")
    sub.add_argument(
        "--minute",
        type=int,
        default=None,
        help="the minute after the full UTC hour the hours begin at (0 to 55 in steps of 5; default: the local zone's)",
    )
    sub = tree.command(
        group,
        "workspace-hours",
        _workspace_hours,
        "the tokens of every session of a workspace per hour, per person and per access kind (any member; feature "
        '"workspace_usage")',
        example="agent-platform subscriptions workspace-hours --org <org_id> --range 24h",
        words=(
            "tokenverbrauch gesamtverbrauch workspace stunde person zugang balken workspace total tokens per hour "
            "per person per access whole organization usage"
        ),
    )
    sub.add_argument("--org", required=True, help="the organization (workspace)")
    sub.add_argument("--range", default=DEFAULT_RANGE, help="1h, 5h, 24h (default), 7d, 30d or 90d")
    sub.add_argument(
        "--minute",
        type=int,
        default=None,
        help="the minute after the full UTC hour the hours begin at (0 to 55 in steps of 5; default: the local zone's)",
    )
