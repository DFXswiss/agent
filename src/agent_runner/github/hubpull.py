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

**The facts of a write** (`facts`, ADR-2032 pull request B): the text rule of `github.update_pull_request`'s pre-check
(`text_gate`) and its executor's first read where no decision rests on it (`pull_update.hub_may_answer`) read the pull
request (`GET /repos/{r}/pulls/{n}`) for its base, labels, head and count of changed files. The facts are as old as
the hub's last read and GitHub guards none of these writes with an expected state, so a decision GitHub does not
guard - the draft state, the label `ci` before a Review 1 - keeps its read of GitHub. They first ask the same route
with `operation=<the asking operation>`, which the hub answers only while its switch `hub_pull_facts` is on; the hub
keeps the same freshness rules as for the brief read without the merge state. The device takes a kept answer in the
shape of GitHub's answer (`_rest`: `state` `closed` for a merged one with `merged` true, `labels` as `{name}`, `user`
`{login}`, `base` `{ref, repo: {default_branch}}`) when it holds every field the caller needs (`need`); for
everything else - `kept` false, a release pull request (GitHub decides `pull_text.release_of`), a field the hub keeps
none of, a refusal (an older hub or the switch off: `400`), a hub out of reach or an answer outside the contract - it
returns None and the caller reads GitHub exactly as before, so nothing is less exact than without the hub; nothing
fails because of this read.

**The end of a pull request** (`outcome`, ADR-2032 S11): the outcome round (`agent_runner.contexts.outcomes`) asks the
same query, with the operation that opened the pull request, for one its conflict watch holds no state of, and takes
open, merged or closed with GitHub's time and the head and base from it. An end without its time (`ended_at` null, or
absent from an older hub) and every other answer than a kept one is None: the round reads GitHub as before.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
FACTS = "&operation={operation}"
"""The query of the facts of a write (`facts`)."""
NODE_RE = re.compile(r"^[A-Za-z0-9_=+/-]{1,128}$")
"""A node ID as the hub keeps it (`hub.core_pull.node_id`) and `pull_update` sends it (`ready_rule.NODE_ID_RE`)."""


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


def _rest(found: Mapping[str, Any], repo: str, number: int) -> dict[str, Any] | None:
    """The hub's facts of a write in the shape of GitHub's answer of the pull request (module docstring), or None."""
    head, base, labels, author = _branch(found.get("head")), found.get("base"), found.get("labels"), found.get("author")
    title, state, draft = found.get("title"), found.get("state"), found.get("draft")
    default = found.get("default_branch")
    if found.get("number") != number or head is None or found.get("release") is not False:
        return None  # another pull request, or a release one: GitHub decides `pull_text.release_of`
    if not isinstance(title, str) or state not in STATES or type(draft) is not bool or not isinstance(author, str):
        return None
    if not isinstance(base, str) or not base or not isinstance(default, str) or not default:
        return None
    if not isinstance(labels, list) or not all(isinstance(name, str) for name in labels):
        return None
    pull: dict[str, Any] = {
        "number": number,
        "title": title,
        "state": STATES[state],
        "merged": state == "merged",
        "draft": draft,
        "labels": [{"name": name} for name in labels],
        "head": head,
        "base": {"ref": base, "repo": {"default_branch": default}},
        "user": {"login": author},
        "html_url": f"{WEB}/{repo}/pull/{number}",
    }
    node, changed = found.get("node_id"), found.get("changed_files")
    if isinstance(node, str) and NODE_RE.fullmatch(node):
        pull["node_id"] = node
    if type(changed) is int and changed >= 0:
        pull["changed_files"] = changed
    return pull


async def _kept_facts(context: Any, session: str, operation: str, repo: str, number: int) -> Mapping[str, Any] | None:
    """The hub's facts of the pull request for `operation` of `session` (module docstring), None for any other answer
    than a kept one: `kept` false, an older hub, the switch off (`400`) or a hub out of reach."""
    sync = runtime(context)
    owner, _, name = repo.partition("/")
    if sync is None or not owner or not name:
        return None
    query = TARGET + FACTS
    target = query.format(owner=quote(owner), name=quote(name), number=number, session=session, operation=operation)
    try:
        answer = await sync.client.request("GET", target)
    except (HubTransportError, HubRefusal):
        return None
    found = answer.get("facts") if isinstance(answer, Mapping) and answer.get("kept") is True else None
    return found if isinstance(found, Mapping) else None


async def facts(holder: Any, repo: str, number: int, need: Sequence[str] = ()) -> dict[str, Any] | None:
    """The hub's facts of the pull request for the write of `holder` (a pre-check request or an operation context:
    its `context`, `session` and `operation`) in the shape of GitHub's answer when they hold every key of `need`;
    None: the caller reads GitHub as before (module docstring)."""
    session, operation = getattr(holder.session, "id", None), getattr(holder.operation, "id", None)
    if session is None or operation is None:
        return None
    found = await _kept_facts(holder.context, session, operation, repo, number)
    pull = _rest(found, repo, number) if found is not None else None
    return pull if pull is not None and all(key in pull for key in need) else None


@dataclass(frozen=True)
class Outcome:
    """What became of a pull request as the hub keeps it: `state` `open`, `merged` or `closed`, GitHub's time of its
    end (None while it is open), the head commit and the base branch."""

    state: str
    at: datetime | None
    head_sha: str
    base: str


async def outcome(context: Any, session: str, operation: str, repo: str, number: int) -> Outcome | None:
    """The outcome of the pull request `operation` of `session` opened, from the hub (module docstring, "The end of a
    pull request"); None: the caller reads GitHub as before."""
    found = await _kept_facts(context, session, operation, repo, number)
    if found is None or found.get("number") != number:
        return None
    state, head, base, ended = found.get("state"), _branch(found.get("head")), found.get("base"), found.get("ended_at")
    if state not in STATES or head is None or not isinstance(base, str) or not base:
        return None
    if state == "open":
        return Outcome("open", None, head["sha"], base)
    if not isinstance(ended, str) or ops.TIME_RE.fullmatch(ended) is None:
        return None
    return Outcome(str(state), datetime.fromisoformat(ended), head["sha"], base)
