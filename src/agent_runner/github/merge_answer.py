"""The executor of `github.merge` (ADR-1905): the hub's merge request, never a merge of the device.

The owner's decision of 2026-12-21 removed the rule that a session never initiates a merge: an authorized agent asks
the hub to merge a finished pull request, and the hub's one merge executor (ADR-1660) merges it after it revalidated
everything at exactly the pinned head. So a session's `github.merge` registers the pull request and head in plaintext
(`merge_release.TARGET`), the hub asks its own merge request of the person the session acts for under that person's
merge grant when it accepts the registration (`agent_hub.merging.requests.for_task`), and its answer
(`merge_release.ANSWER`) is kept with the checks. This executor returns that answer as the result
(`result_github_merge_requested`), or fails with its refusal; it calls no GitHub, writes nothing and decides nothing
(rules E-76 and E-88). Without the hub's answer it fails `upstream_error`: a device never merges in its place.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.credentials import acting
from agent_runner.github.merge_release import ANSWER
from agent_runner.operations.extensions import OperationContext, OperationFailed

MESSAGES = {
    "no_grant": (
        "The hub asked no merge: the person this task acts for has no merge grant of this repository and base. An"
        " admin or a merge manager of the organization grants it (agent-platform merge grant-set); the agent never"
        " grants itself."
    ),
    "release_pull": (
        "The pull request goes into a release branch (staging or main): a release is never merged through github.merge;"
        " it follows the release route of the repository."
    ),
    "opt_out": (
        "A person set this pull request's auto-merge off: the hub asks no merge for it until a person sets it on again."
    ),
    "switch_off": "The workgroup's auto-merge switch is off (the emergency stop): the hub asks no merge now.",
    "not_open": "The pull request is not open any more.",
    "base_mismatch": "The base branch of the pull request changed; read it again.",
    "stale_head": "The head of the pull request is no longer head_sha as the hub keeps it; ask for the new head.",
    "frozen": "The organization's merges are frozen by an admin or a merge manager; nothing was asked.",
    "duplicate": "A merge request of this pull request is live already; the hub carries that one out.",
    "idempotency_mismatch": "This operation's request names another pull request or head than before.",
    "repo": "The repository is not of the form owner/name.",
    "refused": "The hub refused the merge request.",
}
"""The sentence of a refused request by its reason (`agent_hub.merging.requests.for_task`)."""
NOT_KEPT = (
    "The pull request is not one the hub keeps linked to this session's own task: a session asks only for the merge of"
    " its own task's pull request; another one is asked by its own task or its person (agent-platform pr merge)."
)
NO_ANSWER = "The hub sent no merge request for this merge; nothing was merged and the device merges nothing itself."


def result_of(request: Mapping[str, Any]) -> dict[str, Any]:
    """`result_github_merge_requested` of the hub's merge request (`api/objects.json#/$defs/merge_request`)."""
    return {
        "requested": True,
        "request_id": str(request["id"]),
        "number": int(request["number"]),
        "base": str(request["base"]),
        "head_sha": str(request["head_sha"]),
        "state": str(request["state"]),
        "reason": None if request.get("reason") is None else str(request["reason"]),
        "merge_sha": None if request.get("merge_sha") is None else str(request["merge_sha"]),
    }


async def execute(ctx: OperationContext) -> dict[str, Any]:
    """The hub's answer kept with the checks (module docstring): its merge request as the result, or its refusal. An
    operation whose task owner is not known is refused first (`identity_forbidden`, `acting.OWNER_UNKNOWN`), as by
    every GitHub executor: the step acts for the task owner and nobody else."""
    if acting.identity_user(ctx.operation) is None:
        raise OperationFailed("identity_forbidden", message=acting.OWNER_UNKNOWN)
    found = (ctx.operation.checked or {}).get(ANSWER)
    if not isinstance(found, Mapping):
        raise OperationFailed("upstream_error", message=NO_ANSWER)
    request = found.get("merge_request")
    if isinstance(request, Mapping):
        try:
            return result_of(request)
        except (KeyError, TypeError, ValueError):
            raise OperationFailed("upstream_error", message=NO_ANSWER) from None
    error = found.get("error")
    if not isinstance(error, str):
        raise OperationFailed("upstream_error", message=NO_ANSWER)
    reason = found.get("reason")
    message = NOT_KEPT if error == "not_found" else MESSAGES.get(str(reason), MESSAGES["refused"])
    raise OperationFailed(error, message=message)
