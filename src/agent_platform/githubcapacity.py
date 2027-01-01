"""`github capacity [--hours N] [--identity ID [--resource R] [--top N]]`: the GitHub consumption of the platform's
credentials, and `github quota [--range R]`: what is left of their hourly quota over time (ADR-1914).

- Without `--identity`: `GET /v1/platform/github-capacity?hours=<N>` (1 to 168, default 168) - per identity and
  resource the summary (peak hour, 95th percentile hour, margin at the peak, hours with a hold of a lane a person waits
  for, `over_target` against the target share of 60 %), every hour with its limit, use, margin and the counted and held
  requests per lane, and the changes of the limit GitHub named.
- With `--identity`: `GET /v1/platform/github-capacity/breakdown` (`--resource` default `core`, `--hours` 1 to 24,
  `--top` 1 to 25, default 10; ADR-1914 addendum) - that credential's requests per hour and over the window by
  outcome (what the response cache saved), the top endpoints, callers and tasks, and the share of background work.

- `github quota`: `GET /v1/platform/github-quota?range=<R>` (`1h`, `5h`, `24h`, `7d`, `30d`, `90d`, default `24h`),
  every page of it - per credential with its name the share of the hourly `core` quota left in each step, the current
  figure and the held requests, and `free`, whose `percent` is the product of the free shares of all credentials with a
  live window now: the figures of the section "GitHub quota" of the organization's page.

The hosted orchestrator runs these commands for its user (KONZEPT E-91); no page of the web client reads the capacity
and the breakdown yet (ADR-1914 gap G2). The hub refuses anybody without the platform role (`forbidden`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError

HOURS_MAX = 168
DAY_MAX = 24
"""The hours of a breakdown (the hub's `breakdown.MAX_HOURS`)."""
TOP_MAX = 25
RANGES = ("1h", "5h", "24h", "7d", "30d", "90d")
IDENTITY_RE = re.compile(r"^((account|installation|app):[0-9]{1,20}|key:[0-9a-f]{32})$")
RESOURCE_RE = re.compile(r"^[a-z_]{1,32}$")


def capacity(account: Account, hours: int | None = None) -> dict[str, Any]:
    """The capacity view (module docstring); `hours` 1 to `HOURS_MAX`, the hub's default without it."""
    path = "/v1/platform/github-capacity"
    if hours is not None:
        if not 1 <= hours <= HOURS_MAX:
            raise PlatformError("invalid_argument", field="hours")
        path += f"?hours={hours}"
    answer = account.call("GET", path)
    found = answer.get("budgets")
    if not isinstance(found, list) or not isinstance(answer.get("hours"), int):
        raise unverified("response_invalid")
    return {"hours": answer["hours"], "target_share": answer.get("target_share"), "budgets": found}


def breakdown(
    account: Account, identity: str, *, resource: str | None = None, hours: int | None = None, top: int | None = None
) -> dict[str, Any]:
    """One credential's breakdown (module docstring); every argument is checked before the hub is asked."""
    if IDENTITY_RE.fullmatch(identity) is None:
        raise PlatformError("invalid_argument", field="identity")
    query: dict[str, str] = {"identity": identity}
    if resource is not None:
        if RESOURCE_RE.fullmatch(resource) is None:
            raise PlatformError("invalid_argument", field="resource")
        query["resource"] = resource
    if hours is not None:
        if not 1 <= hours <= DAY_MAX:
            raise PlatformError("invalid_argument", field="hours")
        query["hours"] = str(hours)
    if top is not None:
        if not 1 <= top <= TOP_MAX:
            raise PlatformError("invalid_argument", field="top")
        query["top"] = str(top)
    answer = account.call("GET", "/v1/platform/github-capacity/breakdown?" + urlencode(query))
    if not isinstance(answer.get("by_hour"), list) or not isinstance(answer.get("total"), dict):
        raise unverified("response_invalid")
    return dict(answer)


def quota(account: Account, range_id: str | None = None) -> dict[str, Any]:
    """The quota over time (module docstring), every page of it as one answer; `range_id` one of `RANGES`, the hub's
    default without it. The read begins once more when the hub no longer keeps the order of its first page."""
    query: dict[str, str] = {}
    if range_id is not None:
        if range_id not in RANGES:
            raise PlatformError("invalid_argument", field="range")
        query["range"] = range_id
    try:
        return _quota_whole(account, dict(query))
    except PlatformError as error:
        if error.fields.get("hub_error") != "conflict":
            raise
    return _quota_whole(account, query)


def _quota_whole(account: Account, query: dict[str, str]) -> dict[str, Any]:
    """Every page from the first one on, put together."""
    whole = _quota_page(account, query)
    after = whole.pop("next_after", None)
    read: set[str] = set()
    while after is not None:
        if not isinstance(after, str) or after in read:  # a page that leads back to one before would never end
            raise unverified("response_invalid")
        read.add(after)
        query |= {"after": after, "to": whole["to"]}  # every page of one window; `held` and `scarcest` are those of all
        page = _quota_page(account, query)
        if page["times"] != whole["times"]:
            raise unverified("response_invalid")
        whole["lines"] += page["lines"]
        after = page.get("next_after")
        if after is None:
            whole["lines"].sort(key=_quota_order)
    return whole


def _quota_order(line: dict[str, Any]) -> tuple[int, str, str, str]:
    """The order of the hub within a page: installations, Apps, accounts, tokens, each by name."""
    kinds = ("installation", "app", "account", "key")
    return (kinds.index(line["kind"]), line["account"] or "~", line["app"] or "~", line["identity"])


def _quota_page(account: Account, query: dict[str, str]) -> dict[str, Any]:
    path = "/v1/platform/github-quota"
    answer = account.call("GET", f"{path}?{urlencode(query)}" if query else path)
    if not isinstance(answer.get("lines"), list) or not isinstance(answer.get("times"), list):
        raise unverified("response_invalid")
    return dict(answer)


def _quota(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return quota(account, args.range)


def _capacity(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.identity is not None:
        return breakdown(account, args.identity, resource=args.resource, hours=args.hours, top=args.top)
    if args.resource is not None or args.top is not None:
        raise PlatformError("invalid_argument", field="identity")
    return capacity(account, args.hours)


def register(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    sub = tree.command(
        group,
        "capacity",
        _capacity,
        "GitHub use per credential and hour against its limit; with --identity by endpoint, caller and task (admins)",
        example="agent-platform github capacity --hours 24",
        words="kontingent quota kapazitaet capacity limit rate auslastung margin reserve endpunkt aufrufer endpoint",
    )
    sub.add_argument("--hours", type=int, default=None, help="hours back, the current one included (1-168; 1-24)")
    sub.add_argument("--identity", default=None, help="one credential's breakdown, e.g. installation:31")
    sub.add_argument("--resource", default=None, help="the GitHub resource of the breakdown (default core)")
    sub.add_argument("--top", type=int, default=None, help="the largest endpoints, callers and tasks per list (1-25)")
    left = tree.command(
        group,
        "quota",
        _quota,
        "what is left of the hourly GitHub quota over time, per App installation and account (admins)",
        example="agent-platform github quota --range 24h",
        words="kontingent quota frei rest verlauf left remaining chart held zurueckgehalten",
    )
    left.add_argument("--range", default=None, help="the period: 1h, 5h, 24h, 7d, 30d or 90d (default 24h)")
