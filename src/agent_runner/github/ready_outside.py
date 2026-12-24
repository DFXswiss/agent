"""The facts of a Ready outside the core repositories that the device reads at GitHub for the hub (docs/platform/
pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories"; hub side
`agent_hub.records.outside_ready`).

The hub keeps no reader of a repository outside the organization's core list, so for a `github.update_pull_request`
with `draft` false on a draft there it cannot know what GitHub knows. The pre-check (`text_gate.ready_checked`) then
reads it with the operation's own client and names it in the clear beside the target (`ready_target.OUTSIDE`): facts,
never a decision. The hub decides Ready from its row of the pull request, its review records of the head and these
facts, and answers this device to write the Ready itself at exactly that head (`ready_target.parse_device`).

`facts(request, client, pull)` names them only while the hub's answer of `GET /v1/device/core-repos` names
`ready_outside: true` (its switch `pull_records_all_repositories`; a hub without this change would refuse the field)
and does not list the repository; otherwise None, and the target is the one of a core repository as before. Each fact
reuses a reader the device already has:

- `open`, `mergeable`: GitHub's answer of the pull request the pre-check read already (`mergeable` null while GitHub has
  not computed it);
- `checks`: the state of the checks of the head as `github.get_checks` answers it (`merge.checks_of`); a list GitHub
  cuts (`truncated`) never counts as `success`, it is named `pending`;
- `draft_events`: the `ready_for_review` and `convert_to_draft` events of the timeline, newest first, with the actor's
  type, ID and login and the time - null when the timeline does not read or holds more than `EVENTS_MAX` of them (the
  hub then refuses with `facts_unavailable`);
- `auto_ready`: `lifecycle.auto_ready` of the trusted `.github/pr-guard.json` of the default branch's tip
  (`automerge.trusted_config`): false without the file or the key, null when it does not read.

A read of the hub that fails names nothing (the hub then answers `not_coordinated` as before); a read of GitHub that
fails names its fact null where the contract allows it, and fails the pre-check like every other read of the gate
otherwise (`checks`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.github import automerge, merge, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

CORE_TARGET = "/v1/device/core-repos"
"""The hub's core organization and repositories (`contexts.involvement.CORE_TARGET`)."""
EVENTS_MAX = 30
"""The most draft events the device names (`agent_hub.records.outside_ready.EVENTS_MAX`); more are named null."""
TIMELINE_PAGES_MAX = 10
"""The most pages of the timeline read (a hundred events each); a longer timeline names its draft events null."""
DRAFT_EVENTS = frozenset({"ready_for_review", "convert_to_draft"})
CHECKS = frozenset({"success", "pending", "failure", "none"})
ACTOR_TYPE_RE = re.compile(r"^[A-Za-z]{1,32}$")
"""GitHub's type of an actor (`User`, `Bot`, `Organization`), as the contract takes it."""


async def outside(context: Any, repo: str) -> bool:
    """Whether the hub wants the facts of `repo` (module docstring): its answer of `GET /v1/device/core-repos` names
    `ready_outside: true` and does not list the repository; False without the hub's answer."""
    sync = runtime(context)
    if sync is None:
        return False
    try:
        answer = await sync.client.request("GET", CORE_TARGET)
    except (HubTransportError, HubRefusal):
        return False
    listed = answer.get("repositories") if isinstance(answer, Mapping) else None
    if not isinstance(listed, list) or answer.get("ready_outside") is not True:
        return False
    return repo.lower() not in {str(name).lower() for name in listed}


async def facts(context: Any, client: GitHubClient, repo: str, pull: Mapping[str, Any]) -> dict[str, Any] | None:
    """The facts of the pull request `pull` (GitHub's answer) of `repo` for the hub (module docstring), None where the
    hub wants none."""
    if not await outside(context, repo):
        return None
    head = ops.obj(pull.get("head")).get("sha")
    mergeable = pull.get("mergeable")
    return {
        "open": pull.get("state") == "open",
        "checks": await checks(client, repo, head) if isinstance(head, str) else "pending",
        "mergeable": mergeable if isinstance(mergeable, bool) else None,
        "draft_events": await draft_events(client, repo, int(pull["number"])),
        "auto_ready": await auto_ready(client, repo, pull),
    }


async def checks(client: GitHubClient, repo: str, head: str) -> str:
    """The state of the checks of `head` as `github.get_checks` answers it (`merge.checks_of`); a cut list never counts
    as `success`."""
    found = await merge.checks_of(client, repo, head)
    state = found.get("state")
    if state not in CHECKS:
        return "pending"
    return "pending" if state == "success" and found.get("truncated") is True else str(state)


def _event(item: object) -> dict[str, Any] | None:
    """One draft event of the timeline in the contract's form, None for any other event."""
    event = item.get("event") if isinstance(item, Mapping) else None
    if event not in DRAFT_EVENTS or not isinstance(item, Mapping):
        return None
    actor = ops.obj(item.get("actor"))
    kind, number, login, at = actor.get("type"), actor.get("id"), actor.get("login"), item.get("created_at")
    return {
        "event": event,
        "actor_type": kind if isinstance(kind, str) and ACTOR_TYPE_RE.fullmatch(kind) else None,
        "actor_id": number if type(number) is int and 1 <= number <= 2**53 else None,
        "login": login if isinstance(login, str) and ops.LOGIN_RE.fullmatch(login) else None,
        "at": at if isinstance(at, str) and ops.TIME_RE.fullmatch(at) else None,
    }


async def draft_events(client: GitHubClient, repo: str, number: int) -> list[dict[str, Any]] | None:
    """The draft events of the timeline newest first (module docstring); None when it does not read or holds more
    than `EVENTS_MAX`."""
    try:
        items = await client.items(f"/repos/{repo}/issues/{number}/timeline", max_pages=TIMELINE_PAGES_MAX)
    except GitHubError:
        return None
    found = [event for event in (_event(item) for item in items) if event is not None]
    return None if len(found) > EVENTS_MAX else list(reversed(found))


async def auto_ready(client: GitHubClient, repo: str, pull: Mapping[str, Any]) -> bool | None:
    """`lifecycle.auto_ready` of the trusted `.github/pr-guard.json` of the default branch (module docstring): false
    without the file or the key, None when it does not read."""
    base = ops.obj(ops.obj(pull.get("base")).get("repo")).get("default_branch")
    if not isinstance(base, str) or not base:
        return None
    try:
        config = await automerge.trusted_config(client, repo, base)
    except (automerge.Unread, GitHubError):
        return None
    lifecycle = config.get("lifecycle")
    return isinstance(lifecycle, Mapping) and lifecycle.get("auto_ready") is True
