"""The calls that build a group of the merge check (`merging.mergecheck`, ADR-1660 section 4) through the shared
provider's role `coordinator`: the branch `merge-check/<base>` anew at the newest base and the merge of each member into
it with the operation `merge.check`, which admits nothing else (`dfx_app.merge_check`, ADR-1759), then the start of each
light workflow on the built commit with `actions.dispatch`.

The branch is deleted and created, never moved by force, and its merges carry GitHub's mark that starts no workflow, so
a group costs exactly the runs the hub starts. Its name stays the same: a new start cancels the run of the group before
it, and the caches of the checks are found again.

GitHub answers a merge with `201` and its commit, `204` where the branch contains the head already, and `409` for a
conflict: that member is left out. So is one whose merge GitHub refuses by itself (`REFUSALS`), for example because its
head is gone: the calls for the branch right before had the same rights, and a rate limit is an error of the provider.
Any other answer fails the build (`BuildFailed`); nothing of it reaches a base.

Each merge has to stand on the commit before it, the first one on the base. Another process may have created the branch
anew meanwhile (a build over `mergecheck.BUILD_SECONDS`); then the commit is not what this group is, and the build
fails."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_hub import github_access
from agent_hub.coordinator import light
from agent_hub.dfx_app.merge_check import branch_of, message_of
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.merging.mergecheck import Builder, BuildFailed, Built, Member, Order

ROLE, OPERATION, START = "coordinator", "merge.check", "actions.dispatch"
REFUSALS = (403, 404, 422)
"""GitHub's answers that refuse the merge of one member."""


def builder(source: Callable[[], Any], scope: github_access.Scope) -> Builder:
    """The builder of the shared provider (`merging.jobs.wire`): `source` answers the process's provider, `scope` is
    that of its installation."""

    def build(order: Order) -> Built:
        provider, seen = source(), scope.seen()
        if provider is None or not seen.decides(order.repo):
            raise BuildFailed("no_provider")
        if not seen.reaches(order.repo):
            raise BuildFailed("not_found")
        try:
            role = provider.role(ROLE)
            found = _merged(role.client(OPERATION, order.repo, tenant=order.org), order)
            if found.commit is not None and found.members:
                _start(role.client(START, order.repo, tenant=order.org), order, found.commit)
        except DfxAppError as error:
            raise BuildFailed(error.code) from None
        return found

    return build


def _sent(answer: Any, *expected: int) -> Any:
    if int(answer.status) not in expected:
        raise BuildFailed(f"github_{int(answer.status)}")
    return answer


def _merged(client: Any, order: Order) -> Built:
    """The branch at the newest base with every member that merges."""
    at, branch = f"/repos/{order.repo}", branch_of(order.base)
    # 404 and 422: GitHub has no such branch
    _sent(client.request("DELETE", f"{at}/git/refs/heads/{branch}"), 204, 404, 422)
    _sent(client.request("POST", f"{at}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": order.tip}), 201)
    commit: str | None = None
    members: list[Member] = []
    left: list[Member] = []
    conflicts: list[Member] = []
    refused: list[Member] = []
    for each in order.members:
        body = {"base": branch, "head": each.head, "commit_message": message_of(each.number)}
        answer = _sent(client.request("POST", f"{at}/merges", json=body), 201, 204, 409, *REFUSALS)
        if int(answer.status) in REFUSALS:
            refused.append(each)
            continue
        if int(answer.status) == 409:
            left.append(each)
            if commit is None:
                conflicts.append(each)
            continue
        members.append(each)
        if int(answer.status) == 201:
            commit = _made(answer.data, order.tip if commit is None else commit)
    return Built(commit, tuple(members), tuple(left), tuple(conflicts), tuple(refused))


def _made(data: Any, before: str) -> str:
    """The commit of a merge, which has to stand on `before` (module docstring)."""
    made = data.get("sha") if isinstance(data, dict) else None
    parents = data.get("parents") if isinstance(data, dict) else None
    if not isinstance(made, str) or not isinstance(parents, list) or not parents or not isinstance(parents[0], dict):
        raise BuildFailed("invalid_answer")
    if parents[0].get("sha") != before:
        raise BuildFailed("branch_moved")
    return made


def _start(client: Any, order: Order, commit: str) -> None:
    """Start each light workflow once on the built commit."""
    for name in light.workflows_of(order.repo):
        inputs = {"head": commit}
        if light.takes_base(order.repo, name):
            inputs["base"] = order.base
        body = {"ref": branch_of(order.base), "inputs": inputs}
        path = f"/repos/{order.repo}/actions/workflows/{name}/dispatches"
        _sent(client.request("POST", path, json=body), 200, 204)
