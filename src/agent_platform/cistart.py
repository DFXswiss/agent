"""`pr ci-start` and `pr ci-starts`: a member with write rights starts the heavy checks of a pull request head as a
platform action (docs/platform/pull-request-records.md, "The comments end"; the hub's side: `agent_hub.cistart`).

The same action as the control on the web's pull request page, for a local agent and for the hosted orchestrator,
which runs the agent tool for its user (ADR-1528). It asks the hub, which decides and answers at once; the tool never
calls GitHub and decides nothing (KONZEPT E-58).

- **The switch.** Every command asks the hub first (`features.ci_start_action` of the signed `GET /v1/config`, as
  `agent_platform.todos` asks for its feature): while it is not true the command ends as `hub_refused` with `reason`
  `ci_start_action_off`, before any other request, and the comment `/agent-ci run <head sha> [<check> ...]` is the only
  way.
- **The start.** `pr ci-start <owner>/<name>#<n> --head <sha> [--check <name> ...]` asks the hub to start the named
  heavy checks of exactly that head (without `--check`: every heavy check of the base's `.agent/ci.json`), as the
  comment does (`POST /v1/workgroups/{wg}/ci-starts`). The hub stores it `open`; the CI controller takes it on its next
  poll. `pr ci-starts <owner>/<name>#<n>` shows the newest starts with their state (`open`, `taken`, `refused`,
  `expired`) and the reason of a refused one.
- **The workgroup.** `--wg`, else the workgroup of the task the hub links to the pull request (as `pr merge` finds it);
  a pull request the hub does not keep is `hub_refused` `ci_start_not_kept`, one without a task `ci_start_no_task`.
- **Refusals.** The hub's refusal comes as it is, with its `reason`: `forbidden` (no write rights),
  `mode_needs_instruction` (an agent acting as a session), `not_found` (the pull request is linked to no task of the
  workgroup) and `conflict` with `not_open`, `not_the_head`, `review1_missing` or `duplicate`; a start the controller
  refused shows its reason in `pr ci-starts` (`unknown_check`, `not_the_head`, `not_open`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform import prmerge, pulls, sessions
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.pullstate import Hub

FEATURE = "ci_start_action"
CONFIG = "/v1/config"
SWITCHED_OFF = "ci_start_action_off"
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
CHECK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
"""A check name as the comment command reads it (`agent_runner.ci.github.COMMAND`)."""
CHECKS_MAX = 20
"""The most names one start carries (`agent_hub.cistart.models.CHECKS_MAX`)."""
WORDS = "ci checks heavy schwer start starten prüfungen run agent-ci suite"


def enabled(account: Account) -> bool:
    """Whether the hub has the start switched on: `features.ci_start_action` of its signed `GET /v1/config`."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def _workgroup(account: Account, repo: str, number: int, wg: str | None) -> str:
    """`--wg`, else the workgroup of the pull request's task as the hub keeps it (module docstring)."""
    if wg is not None:
        return str(uuid_argument(wg))
    hub = Hub(account)
    org = prmerge._org_of(hub, prmerge._orgs(account, None), repo)
    row = None if org is None else hub.row(org, repo, number)
    if row is None:
        raise PlatformError("hub_refused", reason="ci_start_not_kept")
    task = prmerge._task_of(row)
    if task is None:
        raise PlatformError("hub_refused", reason="ci_start_no_task")
    return str(sessions.task_row(account, task)["wg_id"])


def ci_start(account: Account, ref: str, *, head: str, checks: list[str], wg: str | None) -> dict[str, Any]:
    """`pr ci-start` (module docstring): the stored start as the hub answered it."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    repo, number = pulls.parse_ref(ref)
    if SHA_RE.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    names = sorted(set(checks))
    if len(names) > CHECKS_MAX or any(CHECK_RE.fullmatch(name) is None for name in names):
        raise PlatformError("invalid_argument", reason="check")
    place = _workgroup(account, repo, number, wg)
    body = {"repo": repo.lower(), "number": number, "head_sha": head, "checks": names}
    start = account.call("POST", f"/v1/workgroups/{segment(place)}/ci-starts", body)
    shown = f"{repo}#{number}"
    lines = [
        f"{start.get('state')}: {shown} {head[:12]} checks={','.join(names) or 'every heavy check'}",
        "  > the CI controller takes it on its next poll: pr ci-starts " + shown,
    ]
    return {"pull": shown, "wg_id": place, "start": start, "lines": lines}


def ci_starts(account: Account, ref: str, *, wg: str | None) -> dict[str, Any]:
    """`pr ci-starts` (module docstring): the newest starts of the pull request."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    repo, number = pulls.parse_ref(ref)
    place = _workgroup(account, repo, number, wg)
    query = urlencode({"repo": repo.lower(), "number": number})
    found = account.call("GET", f"/v1/workgroups/{segment(place)}/ci-starts?{query}")
    starts = found.get("starts") if isinstance(found.get("starts"), list) else []
    lines = [
        f"{item.get('state')}: {str(item.get('head_sha'))[:12]} checks={','.join(item.get('checks') or []) or 'heavy'}"
        + (f" reason={item['reason']}" if item.get("reason") else "")
        for item in starts
        if isinstance(item, dict)
    ]
    return {"pull": f"{repo}#{number}", "wg_id": place, "starts": starts, "cut": found.get("cut"), "lines": lines}


def _start(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return ci_start(account, args.pull, head=args.head, checks=args.check or [], wg=args.wg)


def _starts(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return ci_starts(account, args.pull, wg=args.wg)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    start = tree.command(
        group,
        "ci-start",
        _start,
        "start the heavy checks of exactly this head (all, or each --check) as the comment /agent-ci run does; the hub"
        " checks write rights, the head, the open pull request and its Review 1 (only while ci_start_action is on)",
        writes=True,
        example="agent-platform pr ci-start <owner>/<name>#<n> --head <sha> --check <name>",
        words=WORDS,
        then="agent-platform pr ci-starts <owner>/<name>#<n>",
    )
    start.add_argument("pull", help=pulls.PULL_HELP)
    start.add_argument("--head", required=True, help="the head SHA the checks run on (the current head)")
    start.add_argument("--check", action="append", help="a heavy check of .agent/ci.json (repeatable; none: all)")
    start.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
    listed = tree.command(
        group,
        "ci-starts",
        _starts,
        "the newest starts of heavy checks of a pull request with their state and the reason of a refused one",
        example="agent-platform pr ci-starts <owner>/<name>#<n>",
        words=WORDS,
    )
    listed.add_argument("pull", help=pulls.PULL_HELP)
    listed.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
