"""The Ready rule: no path of the platform takes a pull request out of draft before Review 1 and Review 2 of its head
(owner order of 2026-12-15, ADR-1298).

The owner's words after DFXswiss/agent#1290 was marked ready by the platform's App without any review comment at its
head and without CI: "sicherstellen, dass sowas nie wieder passiert". `github.update_pull_request` sent the GraphQL
mutation `markPullRequestReadyForReview` for `draft: false` with no check at all, and nothing else of the platform
judged it. This module is that check; `ready_shapes` and the GitHub client make it the only way out of draft.

**What it asks** (`check`), at exactly the current head of the pull request, the first refusal that holds:

1. `guard_owns_ready`: the repository's trusted `.github/pr-guard.json` on the default branch's tip (read as auto-merge
   reads it, `automerge.trusted_config`) has `lifecycle.enabled` and `lifecycle.auto_ready`: its A38 guard owns Ready,
   so the platform never marks such a pull request ready, also with both reviews - the guard or a person does.
   A file that does not read in the guard's schema is `guard_unreadable`.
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
from agent_runner.github.client import GitHubClient

PREFIX = "ready_rule="
NODE_ID_RE = re.compile(r"^[A-Za-z0-9_=+/-]{1,128}$")
"""The form of a pull request's node id as GitHub answers it (also `pull_update`)."""
CODES: Mapping[str, str] = {
    "guard_owns_ready": (
        "The trusted .github/pr-guard.json of this repository gives Ready to its A38 guard (lifecycle.auto_ready): the"
        " platform never marks its pull requests ready for review; the guard or a person does."
    ),
    "guard_unreadable": (
        "The trusted .github/pr-guard.json of this repository could not be read in the guard's form, so who owns Ready"
        " is not known; the pull request stays a draft."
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
    text = f"{PREFIX}{found}: " + CODES[found].format(model=model or "-")
    return text if note is None else f"{text} ({note})"


def guard_owns(config: Mapping[str, Any]) -> bool:
    """Whether the trusted file gives Ready to the A38 guard (module docstring, point 1)."""
    lifecycle = config.get("lifecycle")
    return isinstance(lifecycle, Mapping) and lifecycle.get("enabled") is True and lifecycle.get("auto_ready") is True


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
    base_ref, default = await automerge._branches(client, repo, pull)
    try:
        config = await automerge.trusted_config(client, repo, default)
    except automerge.Unread:
        raise Denied("guard_unreadable") from None
    if guard_owns(config):
        raise Denied("guard_owns_ready")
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
