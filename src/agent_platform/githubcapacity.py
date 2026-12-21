"""`github capacity [--hours N]`: the consumption of every GitHub credential per hour against its limit (ADR-1914).

A platform admin reads `GET /v1/platform/github-capacity?hours=<N>` (1 to 168, default 168): per identity and resource
the summary - peak hour, 95th percentile hour, margin at the peak, hours with a hold of a lane a person waits for,
`over_target` against the target share of 60 % - and every hour with its limit, use, margin and the counted and held
requests per lane. The same route serves the web client and the hosted orchestrator, which runs this command for its
user (KONZEPT E-91). The hub refuses anybody without the platform role (`forbidden`).
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError

HOURS_MAX = 168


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


def _capacity(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return capacity(account, args.hours)


def register(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    sub = tree.command(
        group,
        "capacity",
        _capacity,
        "the GitHub consumption of every credential per hour against its limit, and its margin (platform admins)",
        example="agent-platform github capacity --hours 24",
        words="kontingent quota kapazitaet capacity limit rate auslastung margin reserve",
    )
    sub.add_argument("--hours", type=int, default=None, help="hours back, the current one included (1-168)")
