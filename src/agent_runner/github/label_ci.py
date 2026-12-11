"""The label `ci` only after a defect-free Review 1 of the current head (ADR-983, the owner's decision of 2026-12-11).

No agent, task, subagent or bot of the platform adds the label `ci` (any case, with surrounding whitespace:
`label_guard.is_ci`) to a pull request or an issue, unless a defect-free Review 1 comment names the pull request's
**current** head. Removing `ci` is always allowed, and so is keeping a `ci` the target already carries (`labels`
replaces the whole set, so a request that lists an existing `ci` again adds nothing). An issue has no head and no
Review 1: an agent never adds `ci` to it, and a new issue never carries it.

- `Facts` - what the device read: whether the labels the operation leaves contain `ci` (`requested`), whether the
  target carries `ci` now (`present`) and whether a defect-free Review 1 comment names its current head (`review1`);
  `None` where nothing was read. `blocked()` is the rule; it fails closed: a fact that is not exactly `True` never lets
  `ci` through. The registration carries the three facts in plaintext (`label_ci`), so the hub, which never sees the
  parameters, refuses on them as well (`agent_hub.operations.labels`, the authoritative refusal).
- `review1_head(comment)` reads a Review 1 comment exactly as the gate `.github/workflows/ci-after-review-1.yml` does:
  its job condition (the marker `<!-- A38-REVIEW:v1 -->`, a first-review title, the compact `"defects":0` in the
  text, a person with an accepted author association or the platform App), then its script - the guard's
  `a38_review.parse_review_block`, the title in the visible text before the block, `defects` the integer 0 and a full
  SHA as `head`. `tests/platform/runner/github/test_label_ci.py` holds it equal to the gate's script on its cases.
- `read_facts(client, repo, number, kind)` reads the facts of an update whose labels name `ci` at GitHub: the pull
  request (`GET /repos/{r}/pulls/{n}`: its labels and head) or the issue (`GET /repos/{r}/issues/{n}`: its labels),
  then the comments of the pull request (at most `COMMENT_PAGES` pages) and, for a person's comment, the poster's
  permission (`write`, `maintain` or `admin`, as the gate's `may_write`; the runner's existing read
  `automerge.may_write`, where a permission that does not read counts as none). A read of the target or the comments
  that fails raises `Unread`: the caller refuses (fail closed).
- `check(facts)` raises the refusal of the runner's local checks (`CheckFailed` `label_forbidden`), `executed(...)` the
  executor's check on fresh facts (`OperationFailed` `label_forbidden`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_cli.a38_review import REVIEW_BEGIN, ReviewError, parse_review_block
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.label_guard import has_ci, outgoing_text
from agent_runner.operations.extensions import CheckFailed, OperationFailed

CODE = "label_forbidden"
"""The operation error code of a refusal (`contracts/enums/operation-error-codes.json`)."""
POINTER = "/params/labels"
LABEL_TYPES = ("github.create_issue", "github.update_issue", "github.update_pull_request")
"""Every `github.*` operation type that sets labels (a test compares them with the contracts)."""
WEB = "web.request"
"""A request with a vault item may reach a GitHub API as well (`web_facts`)."""
HUB_TYPES = (*LABEL_TYPES, WEB)
"""Every type whose registration names `label_ci` (the hub's `agent_hub.operations.labels.LABEL_TYPES`)."""
DATA = "label_ci"
"""The key of the facts in the pre-check data and in the registration."""
HEAD = "label_ci_head"
"""The key of the head the Review 1 was found for, in the pre-check data only (the executor compares it)."""
COMMENT_PAGES = 10
"""At most 1000 comments of a pull request are read for its Review 1 comment (as the CI controller)."""
HUB_API = 2
"""`limits.api` of a hub that takes `label_ci` in a registration (an older hub refuses the unknown field)."""


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `label_ci` in a registration and refuses on it (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


REFUSED = (
    "label_forbidden=ci: The platform adds the label ci to a pull request only once a defect-free Review 1 comment"
    " names its current head, and never to an issue (ADR-983). Leave ci out of labels; a person sets it on GitHub."
    " Removing ci, or keeping a ci the target already carries, is allowed."
)
UNREAD = (
    "label_forbidden=ci: The platform could not read the pull request, its head or its comments at GitHub, so it"
    " cannot tell whether a defect-free Review 1 names the current head; it does not add the label ci (ADR-983)."
    " Request the operation again, or leave ci out of labels."
)
MOVED = (
    "label_forbidden=ci: The pull request's head changed after the platform found its Review 1, so no defect-free"
    " Review 1 names the current head; the label ci was not added (ADR-983)."
)

TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"})
PLATFORM_APPS = frozenset({"dfx-agent[bot]"})
TITLES = ("First review with ", "Erster Review mit ")
COMPACT = '"defects":0'
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass(frozen=True)
class Facts:
    """What the device read (module docstring)."""

    requested: bool
    present: bool | None = None
    review1: bool | None = None
    head: str | None = None
    """The head the Review 1 was looked for (only on the device: the executor compares it with the head it reads)."""

    def blocked(self) -> bool:
        """The rule: the labels the operation leaves contain `ci`, the target does not carry it yet and no defect-free
        Review 1 names the current head. Fails closed: only `True` lets `ci` through."""
        return self.requested is not False and self.present is not True and self.review1 is not True

    def registration(self) -> dict[str, bool | None]:
        """`label_ci` of the registration (`contracts/api/device-operations.request.json`)."""
        return {"requested": self.requested, "present": self.present, "review1": self.review1}

    def data(self) -> dict[str, Any]:
        """The pre-check data: the facts and the head."""
        return {DATA: self.registration(), HEAD: self.head}


class Unread(Exception):
    """A fact could not be read at GitHub: the caller refuses (fail closed)."""


# -- Review 1, as the gate reads it ------------------------------------------------------------------------------


def platform_app(comment: Mapping[str, Any]) -> bool:
    """The comment was posted by the platform App (`user.type` Bot and an allowlisted login)."""
    user = comment.get("user") or {}
    return isinstance(user, Mapping) and user.get("type") == "Bot" and user.get("login") in PLATFORM_APPS


def trusted_person(comment: Mapping[str, Any]) -> bool:
    """A person's comment (`user.type` not Bot) with an accepted author association."""
    user = comment.get("user") or {}
    return isinstance(user, Mapping) and user.get("type") != "Bot" and comment.get("author_association") in TRUSTED


def _condition(body: str) -> bool:
    """The gate's job condition on the text (the poster is checked by `review1_head`)."""
    return REVIEW_BEGIN in body and any(title in body for title in TITLES) and COMPACT in body


def _block(body: str) -> dict[str, Any] | None:
    """The review block as the guard's `parse_review_block` reads it, else None."""
    try:
        return parse_review_block(body)
    except ReviewError:
        return None


def review1_head(comment: object) -> str | None:
    """The head a defect-free Review 1 comment of a trusted poster names, else None (module docstring)."""
    if not isinstance(comment, Mapping):
        return None
    body = comment.get("body")
    if not isinstance(body, str) or not _condition(body) or not (trusted_person(comment) or platform_app(comment)):
        return None
    data = _block(body)
    visible = body[: body.find(REVIEW_BEGIN)].splitlines()
    if data is None or not any(line.strip().startswith(TITLES) for line in visible):
        return None
    defects, head = data.get("defects"), data.get("head")
    clean = isinstance(defects, int) and not isinstance(defects, bool) and defects == 0
    return head if clean and isinstance(head, str) and SHA.fullmatch(head) else None


async def _may_write(client: GitHubClient, repo: str, comment: Mapping[str, Any]) -> bool:
    """The poster has write, maintain or admin permission (`automerge.may_write`, the same read the gate's `may_write`
    makes; a permission that does not read counts as none, so `ci` is refused); the platform App stands for itself."""
    from agent_runner.github.automerge import may_write  # noqa: PLC0415 - automerge imports the executors' modules

    if platform_app(comment):
        return True
    user = comment.get("user") or {}
    login = user.get("login") if isinstance(user, Mapping) else None
    return isinstance(login, str) and bool(login) and await may_write(client, repo, login)


async def review1(client: GitHubClient, repo: str, number: int, head: str) -> bool:
    """A defect-free Review 1 comment of a trusted poster with write access names `head` (module docstring)."""
    try:
        comments = await client.items(f"/repos/{repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
    except GitHubError:
        raise Unread from None
    for comment in comments:
        if review1_head(comment) == head and await _may_write(client, repo, comment):
            return True
    return False


def head_of(data: Mapping[str, Any]) -> str:
    """The head SHA of a pull request answer; `Unread` when it has none."""
    found = data.get("head")
    head = found.get("sha") if isinstance(found, Mapping) else None
    if not isinstance(head, str) or SHA.fullmatch(head) is None:
        raise Unread
    return head


async def read_facts(client: GitHubClient, repo: str, number: int, kind: str) -> Facts:
    """The facts of an update (`kind`: `github.update_pull_request` or `github.update_issue`) whose labels name `ci`
    (module docstring); the caller (`text_gate.labelled`) reads nothing when they leave it out, nor for a new issue."""
    pull = kind == "github.update_pull_request"
    path = f"/repos/{repo}/pulls/{number}" if pull else f"/repos/{repo}/issues/{number}"
    try:
        data = (await client.request("GET", path)).data
    except GitHubError:
        raise Unread from None
    if not isinstance(data, Mapping):
        raise Unread
    if has_ci(data.get("labels")):
        return Facts(requested=True, present=True)
    if not pull:
        return Facts(requested=True, present=False, review1=False)  # an issue has no head and no Review 1
    head = head_of(data)
    return Facts(requested=True, present=False, review1=await review1(client, repo, number, head), head=head)


def web_facts(params: Mapping[str, Any]) -> Facts:
    """The facts of a `web.request`: `requested` when its method, path and body would put `ci` on an issue or pull
    request (`label_guard.outgoing_text`, any host); a web request never carries the check of a Review 1, so `review1`
    is `False` and nothing is read."""
    from agent_runner.vaultuse.web import target  # noqa: PLC0415 - vaultuse.web imports the guard of this package

    found = target(params.get("url"))
    path = "" if found is None else found.path.partition("?")[0]
    sent = outgoing_text(str(params.get("method", "GET")), path, str(params.get("body", "")))
    return Facts(requested=sent is not None, present=None, review1=False)


def check(facts: Facts) -> None:
    """The refusal of the runner's local checks (`CheckFailed` `label_forbidden` with the pointer of `labels`)."""
    if facts.blocked():
        raise CheckFailed(CODE, pointers=[POINTER], message=REFUSED)


def unread() -> CheckFailed:
    return CheckFailed(CODE, pointers=[POINTER], message=UNREAD)


def executed(params: Mapping[str, Any], data: Mapping[str, Any], current: Mapping[str, Any], *, pull: bool) -> bool:
    """The executor's check on fresh facts: `current` is the target as the executor read it just before its write.
    False when the write sets no `ci` (nothing to allow); True when it may (the target carries `ci` already, or - a
    pull request - the pre-check found a defect-free Review 1 of exactly the head it carries now); else
    `OperationFailed` `label_forbidden`. Fails closed: pre-check data without the facts allows nothing."""
    if "labels" not in params or not has_ci(params["labels"]):
        return False
    if has_ci(current.get("labels")):
        return True
    noted = data.get(DATA)
    review = noted.get("review1") if isinstance(noted, Mapping) else None
    if not pull or review is not True:
        raise OperationFailed(CODE, message=REFUSED)
    try:
        head = head_of(current)
    except Unread:
        raise OperationFailed(CODE, message=UNREAD) from None
    if head != data.get(HEAD):
        raise OperationFailed(CODE, message=MOVED)
    return True
