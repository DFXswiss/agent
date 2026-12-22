"""A brief `github.get_pull_request` of a core repository answered from the hub instead of GitHub (ADR-1417 addendum of
2026-12-21; hub side `agent_hub.pulls.device_pull`).

On 2026-12-21 the GitHub account of the sessions ran out of its quota at least four times; operations waited up to
about 25 minutes, review reads among them, and one review was lost because the head moved meanwhile. The reads were of
state the hub's reader already keeps for every pull request of a core repository and reconciles every 60 seconds
(ADR-1137): its state, draft, branches, head, merge state and the CI of its head.

**The read** (`brief`): `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<the operation's session>` (one hub
call). The hub decides whether its state stands in for GitHub's (E-76): it answers the pull request only while its
reader keeps it fresh, for an open one with GitHub's merge state of its current head, and while the session's task has
no write whose effect it may not have read yet; else `kept` false with its reason. The device carries that out: it
takes the answer or, for `kept` false, reads GitHub as before - the known gap of rule E-93 (only the central
synchronizer reads GitHub; KONZEPT part D lists the sessions' own reads), which this read narrows and does not close.
A hub of before this route answers `404`: it keeps nothing for the device, which reads GitHub as before. Anything else
fails the operation visibly (E-76, ADR-820 section 4): a hub out of reach, `429` or `5xx` is `hub_unreachable` and
retried by the pipeline, as `loki.query` does; another refusal and an answer outside the contract (`_pull`) are
`upstream_error`.

**The answer** is the brief answer of `pulls.get_pull_request` with the hub's facts: `state` `closed` for a merged or
closed pull request (GitHub's REST word), `mergeable` true or false (null for a closed one), `mergeable_state` the
hub's display word for GitHub's (`dirty` for a conflict, `draft`, `unstable` while the head's checks fail or run,
else `clean`; display only, as the contract says), `checks.state` the CI of the head, `url` the pull request's address
on GitHub, `review2_model` as always, and `hub_read_at` = `as_of`, so the session sees how old the state is.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from agent_runner.github import ops
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/core-pulls/{owner}/{name}/{number}?session={session}"
WEB = "https://github.com"
REASONS = frozenset({"not_core", "session", "reader", "not_kept", "stale", "mergeable", "written"})
"""The reasons of `kept` false (`contracts/api/device-core-pull.response.json`)."""
NO_ROUTE = 404
UNREACHABLE = "The platform could not reach the hub for the state of the pull request; try again."
REFUSED = "The hub refused the read of the pull request's state ({code}); nothing was read."
BROKEN = "The hub answered the read of the pull request's state with something that is not its contract."
STATES = {"open": "open", "merged": "closed", "closed": "closed"}
CI = frozenset({"success", "failure", "pending", "none"})


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and ops.SHA_RE.fullmatch(value) else None


def _branch(value: object) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    ref, sha = value.get("ref"), _sha(value.get("sha"))
    if not isinstance(ref, str) or not 0 < len(ref.encode()) <= 255 or sha is None:
        return None
    return {"ref": ref, "sha": sha}


def _pull(answer: Mapping[str, Any], number: int) -> dict[str, Any] | None:
    """The hub's pull request when the hub kept it and the answer is the contract's; else None."""
    pull = answer.get("pull") if answer.get("kept") is True else None
    if not isinstance(pull, Mapping) or pull.get("number") != number:
        return None
    head, base = _branch(pull.get("head")), _branch(pull.get("base"))
    title, state, draft = pull.get("title"), pull.get("state"), pull.get("draft")
    mergeable, ci, as_of = pull.get("mergeable"), pull.get("ci"), pull.get("as_of")
    if head is None or base is None or not isinstance(title, str) or state not in STATES or type(draft) is not bool:
        return None
    if mergeable not in ("clean", "conflict", None) or (mergeable is None) != (state != "open") or ci not in CI:
        return None
    try:
        at = datetime.fromisoformat(str(as_of))
    except ValueError:
        return None
    if at.tzinfo is None:
        return None
    facts = {"title": title, "state": state, "draft": draft, "head": head, "base": base, "mergeable": mergeable}
    return {**facts, "ci": ci, "as_of": str(as_of)}


def merge_state(facts: Mapping[str, Any]) -> str:
    """The hub's display word for GitHub's `mergeable_state` (module docstring)."""
    if facts["state"] != "open":
        return "unknown"
    if facts["mergeable"] == "conflict":
        return "dirty"
    if facts["draft"]:
        return "draft"
    return "unstable" if facts["ci"] in ("failure", "pending") else "clean"


async def brief(ctx: OperationContext, repo: str, number: int) -> dict[str, Any] | None:
    """The brief answer from the hub (module docstring) without `review2_model`, or None: read GitHub."""
    sync = runtime(ctx.context)
    owner, _, name = repo.partition("/")
    if sync is None or not owner or not name:
        return None
    target = TARGET.format(owner=quote(owner), name=quote(name), number=number, session=ctx.session.id)
    try:
        answer = await sync.client.request("GET", target)
    except HubTransportError:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
    except HubRefusal as refused:
        if refused.status == NO_ROUTE:
            return None  # a hub of before this route keeps nothing for the device: GitHub, as before
        if refused.status == 429 or refused.status >= 500:
            raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
        raise OperationFailed("upstream_error", message=REFUSED.format(code=refused.code)) from None
    if isinstance(answer, Mapping) and answer.get("kept") is False and answer.get("reason") in REASONS:
        return None  # the hub's decision: GitHub answers
    facts = _pull(answer, number) if isinstance(answer, Mapping) else None
    if facts is None:
        raise OperationFailed("upstream_error", message=BROKEN)
    open_ = facts["state"] == "open"
    return {
        "number": number,
        "title": facts["title"],
        "body": None,
        "state": STATES[facts["state"]],
        "draft": facts["draft"],
        "head": facts["head"],
        "base": facts["base"],
        "url": f"{WEB}/{repo}/pull/{number}",
        "mergeable": (facts["mergeable"] == "clean") if open_ else None,
        "mergeable_state": merge_state(facts),
        "checks": {"state": facts["ci"]},
        "files": [],
        "comments": [],
        "truncated": False,
        "brief": True,
        "hub_read_at": facts["as_of"],
    }
