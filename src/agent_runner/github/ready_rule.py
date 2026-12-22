"""The Ready rule: no path of the platform takes a pull request out of draft before Review 1 and Review 2 of its head
(owner order of 2026-12-15, ADR-1298).

The owner's words after DFXswiss/agent#1290 was marked ready by the platform's App without any review comment at its
head and without CI: "sicherstellen, dass sowas nie wieder passiert". `github.update_pull_request` sent the GraphQL
mutation `markPullRequestReadyForReview` for `draft: false` with no check at all, and nothing else of the platform
judged it. This module is that check; `ready_shapes` and the GitHub client make it the only way out of draft.

**What it asks** (`check`), at exactly the current head of the pull request, the first refusal that holds:

1. Who asks is no condition (ADR-1905, the owner's decision of 2026-12-21): an authorized agent's session takes a
   finished draft out of draft like a person. The former refusal `guard_owns_ready` - where the trusted
   `.github/pr-guard.json` sets `lifecycle.auto_ready`, only the guard or a person marked ready - is withdrawn: it left
   finished drafts of repositories whose guard no longer runs (DFXswiss/agent since ADR-871 phase 3, #1893) without
   any way out but a person's click. `lifecycle.auto_ready` still lets a repository's own guard mark ready as well.
   A person's draft hold still holds, before any review is read: a person's `convert_to_draft` newer than the newest
   Ready of a person (the issue timeline, `hold_of`) refuses `draft_hold`, a timeline that does not read
   `draft_hold_unavailable`; the platform's own draft events (a bot or app, and the user account the operation acts
   as, `own_accounts`) hold nothing, so a session that set its own pull request back to draft can take it out again.
2. The A38 review comments of the head, read with the merge's own rule (`review_rule.facts` and `review_rule.code`, the
   A38 guard's selection and parser, no parser of this module): a valid Review 1 and a Review 2 with `defects` 0 that
   both name exactly the head (or a head the visual baseline carry of ADR-1525 keeps for it), and, where the approval
   policy's base names `review2_model`, that model on every pass lane. The codes are those of the merge
   (`review_unreadable`, `review1_missing`, `review_head_mismatch`, `review2_missing`, `review2_defects`,
   `review2_model`).
   Every repository and base is judged (`need_of`): where the approval policy serves neither (no `a38` reviews there),
   the rule still asks for both reviews, without a model - for Ready, "no rule" never means "allowed" (fail closed).
   A policy that does not load is `review_unreadable`.
3. No waiver: `one_review_authors` of the trusted file does not waive Review 2 here either (as ADR-1153 for a merge).

Every fact that does not read refuses; a transient GitHub failure is raised as its `GitHubError`.

**The refusal** (`refusal_text`): `rights_denied` (no new code: an older runner or guest does not know one) with the
message `ready_rule=<code>: <sentence>`. A new pull request that is not a draft is `new_pull_not_draft` (its head can
carry no review comment yet), and a write the GitHub client refused for want of a permit `ready_not_permitted`
(`ready_shapes.MESSAGE`).

**The permit** (`permit`): only a `Permit` that `check` returned after the rule passed opens the GitHub client for the
mutation of exactly that pull request (`ready_shapes.PERMIT`: its node id and `owner/name#n`), for the block only.

Where it runs: the pre-check of `github.update_pull_request` (`text_gate.ready_checked`, a local rejection the hub
records), the executor right before the mutation (`pull_update`, the head may have moved), and - through the client -
every other path of the runner, which has no permit and is refused.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import ops, ready_shapes, review_rule
from agent_runner.github.client import GitHubClient, GitHubError

PREFIX = "ready_rule="
NODE_ID_RE = re.compile(r"^[A-Za-z0-9_=+/-]{1,128}$")
"""The form of a pull request's node id as GitHub answers it (also `pull_update`)."""
CODES: Mapping[str, str] = {
    "draft_hold": (
        "A person set this pull request to draft ({note}) after its newest Ready by a person: the hold keeps it a draft"
        " until a person marks it ready; the platform does not take it out of draft."
    ),
    "draft_hold_unavailable": (
        "The pull request's timeline could not be read, so a person's draft hold is not known; the pull request stays"
        " a draft."
    ),
    "review_unreadable": "The A38 review comments of the head could not be read; the pull request stays a draft.",
    "review1_missing": (
        "Review 1 of this head is missing: a pull request leaves draft only after the Review 1 comment of exactly its"
        " current head."
    ),
    "review_head_mismatch": (
        "The review comment names an older head with code changes after it, or a head that is not this pull request:"
        " post the review again for exactly the current head before it leaves draft."
    ),
    "review2_missing": (
        "Review 2 of this head is missing: a pull request leaves draft only after the Review 2 comment of exactly its"
        " current head (one_review_authors of .github/pr-guard.json does not waive it here)."
    ),
    "review2_defects": (
        "Review 2 of this head found defects: fix every one and review the new head; the pull request stays a draft."
    ),
    "review2_model": (
        "Review 2 of this head does not name the model the rules of its base name ({model}) on every pass lane: run"
        " Review 2 with that model for exactly this head; the pull request stays a draft."
    ),
    "new_pull_not_draft": (
        "A new pull request is always opened as a draft (draft true): its head carries no Review 1 and Review 2 comment"
        " yet."
    ),
    "ready_not_permitted": ready_shapes.MESSAGE.split(": ", 1)[1],
}
"""The refusal codes in the order they are checked, with their sentence."""


class Denied(Exception):
    """The Ready rule refuses: `code` of `CODES` and the model of Review 2 the base names (`review2_model`)."""

    def __init__(self, code: str, model: str | None = None, note: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.model = model
        self.note = note
        """A sentence the refusal adds to its code's (`decision_missing review2_models`, ADR-1882); None for none."""


_SEAL = object()


@dataclass(frozen=True)
class Permit:
    """What `check` returns once the rule passed: the pull request it may take out of draft (`permit`)."""

    node_id: str
    repo: str
    number: int
    seal: object = field(default=None, repr=False, compare=False)


def refusal_text(found: str, model: str | None = None, note: str | None = None) -> str:
    """`ready_rule=<code>: <sentence>` of a code of `CODES`, with `note` in parentheses after it when given."""
    if found == "draft_hold":
        return f"{PREFIX}{found}: " + CODES[found].format(note=note or "-")
    text = f"{PREFIX}{found}: " + CODES[found].format(model=model or "-")
    return text if note is None else f"{text} ({note})"


TIMELINE_KINDS = frozenset({"ready_for_review", "convert_to_draft"})


def own_accounts(client: GitHubClient) -> frozenset[int]:
    """The GitHub account IDs the platform acts as through `client` - the connected account of the token
    (`client.account`) and the bot user of a company App (`client.bot_id`) - whose draft events are the platform's own,
    as the guard skips its own account (`guard_user_id`)."""
    found = (getattr(client, "account", None), getattr(client, "bot_id", None))
    return frozenset(one for one in found if isinstance(one, int) and not isinstance(one, bool))


def hold_of(events: list[Any], own: frozenset[int] = frozenset()) -> tuple[str, str | None]:
    """A person's draft hold in the timeline `events` (oldest first, as GitHub answers them), read as the A38 guard
    reads it (`agent_cli.a38_guard.load_draft_hold`): newest first, a person's `ready_for_review` ends every older hold,
    a person's `convert_to_draft` newer than it holds (`("held", "<login> at <time>")`), a bot's or an app's draft or
    ready event and one of an account of `own` (`own_accounts`, a user account the platform acts as) - the platform's
    own - hold nothing (`("none", None)`); an entry that does not read where it could hide a hold is
    `("unavailable", None)`. Unlike the guard, a review comment never ends a person's hold here: only a person's Ready
    does (point 1 of the module docstring)."""
    for event in reversed(events):
        if not isinstance(event, Mapping) or not isinstance(event.get("event"), str):
            return "unavailable", None
        if event["event"] not in TIMELINE_KINDS:
            continue
        actor = event.get("actor")
        if not isinstance(actor, Mapping) or not isinstance(actor.get("type"), str):
            return "unavailable", None
        if actor["type"] != "User" or actor.get("id") in own:
            continue
        if event["event"] == "ready_for_review":
            return "none", None
        login, at = actor.get("login"), event.get("created_at")
        if not isinstance(login, str) or not isinstance(at, str):
            return "unavailable", None
        return "held", f"{login} at {at}"
    return "none", None


async def need_of(client: GitHubClient, repo: str, base_ref: str) -> review_rule.Requirement:
    """What Review 2 must name (module docstring, point 2): the merge's requirement where the approval policy asks for
    `a38` reviews, else both reviews without a model. `approval_policy.PolicyInvalid` for a policy that does not
    load."""
    found = await review_rule.requirement(client, repo, base_ref)
    return found if found is not None else review_rule.Requirement()


async def check(client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any]) -> Permit:
    """The Ready rule for pull request `number` of `repo` as GitHub answered it (`GET /pulls/{n}`, `pull`): its
    `Permit`, or `Denied` with the first code that holds (module docstring). `GitHubError` for a transient failure."""
    from agent_runner.github import approval_policy, automerge, review2_decision  # noqa: PLC0415 - see the merge

    head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE).lower()
    node = ops.text(pull.get("node_id"), NODE_ID_RE)
    base_ref, _default = await automerge._branches(client, repo, pull)
    try:
        events = await client.items(f"/repos/{repo}/issues/{number}/timeline")
    except GitHubError as error:
        if error.kind == "not_found" or error.status in (401, 403):
            raise Denied("draft_hold_unavailable") from None
        raise
    state, held = hold_of(list(events), own_accounts(client))
    if state == "held":
        raise Denied("draft_hold", note=held)
    if state != "none":
        raise Denied("draft_hold_unavailable")
    try:
        need = await need_of(client, repo, base_ref)
    except review2_decision.DecisionMissing:  # the hub's decision is not known yet: refused visibly (ADR-820 §4, §5)
        raise Denied("review_unreadable", note=review2_decision.MISSING) from None
    except approval_policy.PolicyInvalid:
        raise Denied("review_unreadable") from None
    found = review_rule.code(await review_rule.facts(client, repo, number, head, need))
    if found is not None:
        raise Denied(found, need.model)
    return Permit(node, repo, number, _SEAL)


async def refusal(
    client: GitHubClient, repo: str, number: int, *, pull: Mapping[str, Any], failure: Callable[..., Exception]
) -> Permit:
    """`check`, its `Denied` raised as `failure("rights_denied", message=refusal_text(...))` (a pre-check's
    `CheckFailed`, an executor's `OperationFailed`)."""
    try:
        return await check(client, repo, number, pull)
    except Denied as denied:
        raise failure("rights_denied", message=refusal_text(denied.code, denied.model, denied.note)) from None


@contextmanager
def permit(found: Permit) -> Iterator[None]:
    """Let the GitHub client take exactly the pull request of `found` out of draft in the block (module docstring,
    "The permit"); `ValueError` for a `Permit` that `check` did not return."""
    if not isinstance(found, Permit) or found.seal is not _SEAL:
        raise ValueError("a Ready permit comes only from ready_rule.check")
    ids = frozenset({found.node_id, ready_shapes.pull_key(found.repo, found.number)})
    token = ready_shapes.PERMIT.set(ids)
    try:
        yield
    finally:
        ready_shapes.PERMIT.reset(token)
