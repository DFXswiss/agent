"""A brief `github.get_pull_request` of a core repository answered from the hub instead of GitHub (ADR-1417 amendment of
2026-12-21; hub side `agent_hub.pulls.device_pull`).

On 2026-12-21 the GitHub account of the sessions ran out of its quota at least four times; operations waited up to
about 25 minutes, review reads among them, and one review was lost because the head moved meanwhile. The reads were of
state the hub's reader already keeps for every pull request of a core repository and reconciles every 60 seconds
(ADR-1137): its state, draft, branches, head, merge state and the CI of its head.

**The read** (`brief`): `GET /v1/device/core-pulls/{owner}/{name}/{number}` (one hub call). The hub answers the pull
request only while its reader keeps it fresh (at most 120 seconds, `as_of`) and, for an open one, with GitHub's merge
state of its current head; else `kept` false, and the executor reads GitHub as before. So does every failure of that
call (the hub out of reach, a refusal, an answer that is not the contract's: `_pull`) - nothing waits for the hub.

**Own writes go to GitHub** (`_written`): when this task wrote to the repository since the hub's state (`as_of`, less
`SKEW_S` for the two clocks) or has such a write still running - a push, a rebase, a change of the pull request, a
workflow dispatch, a merge (`WRITES`) - the hub may not have seen it yet: GitHub answers. A finished push or rebase
whose new head is the hub's head is the exception (`MOVES`): the hub saw it, so the review that follows a push reads
the hub as soon as the hub has the new head (from GitHub's delivery of the push or the next reconciliation).

**The answer** is the brief answer of `pulls.get_pull_request` with the hub's facts: `state` `closed` for a merged or
closed pull request (GitHub's REST word), `mergeable` true or false (null for a closed one), `mergeable_state` the
hub's display word for GitHub's (`dirty` for a conflict, `draft`, `unstable` while the head's checks fail or run,
else `clean`; display only, as the contract says), `checks.state` the CI of the head, `url` the pull request's address
on GitHub, `review2_model` as always, and `hub_read_at` = `as_of`, so the session sees how old the state is.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_runner.github import ops
from agent_runner.operations import records as op_records
from agent_runner.operations.extensions import OperationContext
from agent_runner.orgs.db import session
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/core-pulls/{owner}/{name}/{number}"
WEB = "https://github.com"
SKEW_S = 30.0
"""How far the clocks of the hub and of this device may differ for `_written` (as `pulls.OWN_SKEW_S`)."""
WRITES = (
    "github.push",
    "github.rebase",
    "github.create_pull_request",
    "github.update_pull_request",
    "github.update_issue",
    "github.workflow_dispatch",
    "github.rerun",
    "github.merge",
)
"""Operation types that change what a brief answer names on GitHub (head, state, draft, title, merge state, checks);
`github.merge_base` and `github.commit` change nothing there until the push."""
MOVES = ("github.push", "github.rebase")
"""Writes that move the head: one whose new head is the hub's head was seen by the hub already."""
STATES = {"open": "open", "merged": "closed", "closed": "closed"}
CI = frozenset({"success", "failure", "pending", "none"})

_WRITTEN = (
    "SELECT EXISTS (SELECT 1 FROM runner.operation WHERE task_id = %(task)s AND type = ANY(%(writes)s)"
    " AND lower(params->>'repo') = %(repo)s AND (state = ANY(%(open)s) OR updated_at >= %(since)s)"
    " AND NOT (type = ANY(%(moves)s) AND state = 'succeeded'"
    " AND COALESCE(result->>'sha', result->>'new_sha') = %(head)s))"
)


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and ops.SHA_RE.fullmatch(value) else None


def _branch(value: object) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    ref, sha = value.get("ref"), _sha(value.get("sha"))
    if not isinstance(ref, str) or not 0 < len(ref.encode()) <= 255 or sha is None:
        return None
    return {"ref": ref, "sha": sha}


def _pull(answer: Mapping[str, Any], number: int) -> tuple[dict[str, Any], datetime] | None:
    """The hub's pull request and its `as_of` when the hub kept it and the answer is the contract's; else None."""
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
    return {**facts, "ci": ci, "as_of": str(as_of)}, at


async def _written(ctx: OperationContext, repo: str, since: datetime, head: str) -> bool:
    """Whether this task wrote to the repository since `since` or has such a write still running (module docstring); a
    finished push or rebase whose new head is the hub's `head` counts for nothing, the hub saw it."""
    values = {
        "task": ctx.session.task_id,
        "writes": list(WRITES),
        "repo": repo.lower(),
        "open": list(op_records.OPEN),
        "since": since - timedelta(seconds=SKEW_S),
        "moves": list(MOVES),
        "head": head,
    }
    async with session(ctx.context.pool) as conn:
        cursor = await conn.execute(_WRITTEN, values)
        found = await cursor.fetchone()
    return bool(found and found[0])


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
    try:
        answer = await sync.client.request("GET", TARGET.format(owner=owner, name=name, number=number))
    except (HubTransportError, HubRefusal):
        return None
    found = _pull(answer, number) if isinstance(answer, Mapping) else None
    if found is None or await _written(ctx, repo, found[1], found[0]["head"]["sha"]):
        return None
    facts = found[0]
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
