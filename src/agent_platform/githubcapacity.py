"""`github capacity [--hours N] [--identity ID [--resource R] [--top N]]`: the GitHub consumption of the platform's
credentials (ADR-1914).

- Without `--identity`: `GET /v1/platform/github-capacity?hours=<N>` (1 to 168, default 168) - per identity and
  resource the summary (peak hour, 95th percentile hour, margin at the peak, hours with a hold of a lane a person waits
  for, `over_target` against the target share of 60 %), every hour with its limit, use, margin and the counted and held
  requests per lane, and the changes of the limit GitHub named.
- With `--identity`: `GET /v1/platform/github-capacity/breakdown` (`--resource` default `core`, `--hours` 1 to 24,
  `--top` 1 to 25, default 10; ADR-1914 addendum) - that credential's requests per hour and over the window by
  outcome (what the response cache saved), the top endpoints, callers and tasks, and the share of background work.

The hosted orchestrator runs this command for its user (KONZEPT E-91); no page of the web client reads these routes
yet (ADR-1914 gap G2). The hub refuses anybody without the platform role (`forbidden`).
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
        example="agent-platform github capacity --identity installation:31 --hours 24",
        words="kontingent quota kapazitaet capacity limit rate auslastung margin reserve endpunkt aufrufer endpoint",
    )
    sub.add_argument("--hours", type=int, default=None, help="hours back, the current one included (1-168; 1-24)")
    sub.add_argument("--identity", default=None, help="one credential's breakdown, e.g. installation:31")
    sub.add_argument("--resource", default=None, help="the GitHub resource of the breakdown (default core)")
    sub.add_argument("--top", type=int, default=None, help="the largest endpoints, callers and tasks per list (1-25)")
