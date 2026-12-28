"""`release overview`: what the release pull request `staging` -> `main` of DFXswiss/agent brings and the one reason why
it takes no approval now (ADR-1821 section 12) - the agent tool's twin of the web client's
`web/src/core/release/overview.ts`.

It reads `GET /v1/workgroups/{wg}/release-overview` and answers the hub's own words: the head and the head of `main`,
the pull requests, migrations and feature switches the hub read of exactly this pair (null while it read none), the
checks of the head by name, the open ones an exception must name (`open`), whether the asking person
may give one (`exception`), `lock`, and what that person may do through their own GitHub account whatever `lock` says
(`own`, ADR-3726; null from an older hub, which answers none).
Approving, with an exception or without, is the person's gesture with
their passkey in the web client and is not offered here (ADR-1528 section 3).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.deploy import RELEASE_REPOSITORY
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

FIELDS = (
    "pull",
    "head",
    "base",
    "read_at",
    "pulls",
    "pulls_total",
    "migrations",
    "switches",
    "checks",
    "checks_state",
    "open",
    "exception",
    "lock",
)
"""The fields of the hub's answer, all of them and no other but `own`."""
BROUGHT = ("read_at", "pulls", "pulls_total", "migrations", "switches")
"""What the hub read of exactly this pair of head and base: all of it or none."""


def release_overview(account: Account, wg: str, pull: int) -> dict[str, Any]:
    """The hub's overview of the release pull request `pull` in `wg` (module docstring)."""
    query = urlencode({"repo": RELEASE_REPOSITORY, "number": str(pull)}, quote_via=quote)
    answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/release-overview?{query}")
    whole = set(answer) - {"own"} == set(FIELDS) and answer["pull"] == pull
    if not whole or len({answer[name] is None for name in BROUGHT}) != 1:
        raise unverified("response_invalid")
    return {**{name: answer[name] for name in FIELDS}, "own": answer.get("own")}


def _release_overview(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.pull < 1:
        raise PlatformError("invalid_argument", reason="pull")
    return release_overview(account, uuid_argument(args.wg), args.pull)


def register(tree: Tree) -> None:
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    sub = tree.command(
        group,
        "overview",
        _release_overview,
        "what a release brings: its pull requests, commit, checks, migrations and feature switches, and the one reason"
        " that locks its approval (you approve with your passkey in the web client)",
        example="agent-platform release overview --wg <wg_id> --pull <n>",
        words="freigabe release übersicht produktion inhalt prüfungen migrationen schalter gesperrt overview lock",
    )
    sub.add_argument("--wg", required=True, help="the workgroup that links the release pull request")
    sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
