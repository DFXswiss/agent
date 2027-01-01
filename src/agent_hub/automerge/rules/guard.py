"""The facts `draft_hold`, `review1` and `review2` of auto-merge as the A38 guard reads them (ADR-1316 P5, piece 3): the
backbone's call `guarded(read, repo, number, pull, head)` (`agent_hub.automerge.rules.__init__`), the hub's copy of
`agent_runner.github.automerge.guard_sync`.

It reads through the backbone's `read.GitHubRead` what the guard read with its own client: the pull request is the
backbone's (`pull`, checked as `a38_guard.fetch_pull` checks it: `snapshot_of`), then its comments (at most
`COMMENT_PAGES` pages, `a38_guard.collect_comments`), its file list (`readme_only.list_pull_files`: a list at GitHub's
cap of 3000 files is no list), GitHub's answers the selection asks for (`guard_reviews.Get`) and the issue timeline
(`a38_guard.load_draft_hold`, newest first). It applies the guard's selection (`guard_reviews.guard_reviews`, the copy
of `agent_cli.a38_review`) and the draft hold (`draft_hold.draft_hold`).

Two facts the device had that the hub has not:

- The merge account's own GitHub user (`resolve_own_user`) is sealed from the hub. The guard skipped that user's
  comments and its draft events; here no user is skipped (`NO_GUARD`, as `review_rule.NO_GUARD`), and the guard's own
  draft events are those of a `Bot` actor, which never hold.
- The device read the timeline page by page from the newest; the hub reads it whole and walks it from the newest, so a
  page that does not read makes the hold `unavailable` also where the device had found a hold on a newer page first.

Failures fail closed where the device's did: a pull request out of the guard's form is `unavailable` with both reviews
`missing`, a read of the reviews' facts that fails leaves both `missing`, a timeline that does not read is
`unavailable`. A `read.HOLDING` code is re-raised.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from agent_hub.automerge.rules import draft_hold, guard_reviews, policy, visual_copy
from agent_hub.automerge.rules.read import GitHubRead, is_holding
from agent_hub.pulls.github_app import GitHubAppError

NO_GUARD = 0
"""The guard's own user: GitHub has no user 0, so no comment or draft event is skipped as the guard's own."""
COMMENT_PAGES = 20
"""`a38_guard.MAX_COMMENT_PAGES_ITEMS` (2000) in pages of 100: the comments and the timeline the guard read at most."""
FILE_PAGES = 30
FILES_CAP = 3000
"""`readme_only.GITHUB_PR_FILES_CAP`: a file list this long may be cut, so it is no list."""
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{64}|[0-9a-f]{40})$")
BASE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,74}")


@dataclass(frozen=True)
class Guarded:
    """The facts of the guard (`automerge.Guarded` without the merge account): `draft_hold` (`none`, `held`, `pending`,
    `unavailable`), `review1` and `review2` (`clean`, `defects`, `missing`), and the people of the head (`people`: the
    author and the posters of the counted comments, None when they cannot be read), and the texts of the counted
    Review 1 and Review 2 comments (`bodies`, for the class they confirm: `declared.confirmation`)."""

    draft_hold: str
    review1: str = "missing"
    review2: str = "missing"
    people: frozenset[int] | None = None
    bodies: tuple[str | None, str | None] = (None, None)
    ready_hold: Mapping[str, Any] = field(default_factory=lambda: dict(draft_hold.UNREAD))
    """A person's draft hold as the hub's Ready rule reads it (`draft_hold.ready_hold`, ADR-1905 and ADR-1939), from
    the same timeline as `draft_hold`."""
    held_at: str | None = None
    """While the switch `records_decide` is on (`guarded` with `records`): the time a person set the pull request to
    draft for a hold that holds (`draft_hold.held_since`), which the Review 1 record of exactly the head releases at the
    decision; None otherwise."""
    carried_review: bool = False
    """A counted review names an earlier head the visual baseline carry keeps (`guard_reviews.GuardReviews`)."""


@dataclass(frozen=True)
class Snapshot(guard_reviews.Snapshot):
    """What the guard reads of the pull request (`a38_guard.PullSnapshot`) that the facts need, with `draft`."""

    draft: bool = False


def _repo(value: object) -> str:
    if not isinstance(value, str) or REPO_RE.match(value) is None:
        raise ValueError("repo must be owner/name")
    return value


def _sha(value: object) -> str:
    if not isinstance(value, str) or SHA_RE.match(value.lower()) is None:
        raise ValueError("sha must be a 40- or 64-character lowercase hex SHA")
    return value.lower()


def _base(value: object) -> str:
    if not isinstance(value, str) or not BASE_RE.fullmatch(value):
        raise ValueError("base ref must be a bounded branch name")
    if ".." in value or "//" in value or value.endswith(("/", ".", ".lock")):
        raise ValueError("invalid base branch name")
    return value


def snapshot_of(repo: str, data: object) -> Snapshot:
    """The pull request checked as `a38_guard.fetch_pull` checks it; `ValueError` where the guard raised its
    `GuardError`."""
    repo = _repo(repo)
    if not isinstance(data, dict):
        raise ValueError("pull response is not an object")
    head, base, user = data.get("head") or {}, data.get("base") or {}, data.get("user") or {}
    if not isinstance(head, dict) or not isinstance(base, dict) or not isinstance(user, dict):
        raise ValueError("pull payload missing head/base/user")
    base_repo, head_repo = base.get("repo"), head.get("repo")
    if data.get("state") == "closed" and head_repo is None:
        head_repo = {"full_name": repo}
    if not isinstance(base_repo, dict) or not isinstance(head_repo, dict):
        raise ValueError("pull repositories missing")
    if _repo(base_repo.get("full_name")).lower() != repo.lower():
        raise ValueError("pull base repository differs from requested repository")
    _repo(head_repo.get("full_name"))
    head_sha, base_sha = head.get("sha"), base.get("sha")
    if not isinstance(head_sha, str) or not isinstance(base_sha, str):
        raise ValueError("pull head/base sha missing")
    _base(base.get("ref"))
    author_id = user.get("id")
    if type(author_id) is not int or author_id <= 0:
        raise ValueError("pull author id must be numeric")
    if type(base_repo.get("private")) is not bool:
        raise ValueError("pull repository visibility must be a JSON boolean")
    state = data.get("state")
    if state not in {"open", "closed"}:
        raise ValueError("pull state missing")
    default = base_repo.get("default_branch")
    if state == "open":
        if not isinstance(default, str) or not default:
            raise ValueError("pull repository default_branch missing or invalid")
        _base(default)
    return Snapshot(author_id, _sha(head_sha), _sha(base_sha), data.get("draft") is True)


def _model(repo: str, base_ref: str) -> str | None:
    """The model of Review 2 the policy names (`review_rule.central_model`); None when the policy does not load."""
    try:
        return policy.load().review2_model(repo, base_ref)
    except ValueError:
        return None


def _fallback(repo: str, base_ref: str) -> str | None:
    """The model a Review 2 may name instead of `_model` for a pull request whose task fell back (ADR-1882 amendment
    of 2026-12-23, `policy.Policy.review2_fallback`); None when the policy does not load."""
    try:
        return policy.load().review2_fallback(repo, base_ref)
    except ValueError:
        return None


def _getter(read: GitHubRead) -> guard_reviews.Get:
    """The guard's `api.request("GET", path)` over the backbone's read: GitHub's `404` is the status 404, a
    `read.HOLDING` code is `guard_reviews.RateLimited` (its cause the original), any other failure stays a failure."""

    async def get(path: str) -> tuple[int, Any]:
        address, _, query = path.partition("?")
        params = dict(item.split("=", 1) for item in query.split("&")) if query else None
        try:
            return 200, await read.get(address, params)
        except GitHubAppError as error:
            if is_holding(error):
                raise guard_reviews.RateLimited from error
            if error.code == "not_found":
                return 404, None
            raise

    return get


async def _files(read: GitHubRead, repo: str, number: int) -> list[Mapping[str, Any]] | None:
    """The pull request's file list (`readme_only.list_pull_files`); None when it does not read or may be cut."""
    try:
        items = await read.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    if len(items) >= FILES_CAP or not all(isinstance(item, Mapping) for item in items):
        return None
    return items


async def _timeline(read: GitHubRead, repo: str, number: int) -> list[Any] | None:
    """The issue timeline newest first; None when it does not read."""
    try:
        items = await read.items(f"/repos/{repo}/issues/{number}/timeline", max_pages=COMMENT_PAGES)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    return list(reversed(items))


async def guarded(
    read: GitHubRead,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    head: str,
    *,
    fell_back: bool = False,
    classes: bool = False,
    records: bool = False,
    rules_at: str | None = None,
) -> Guarded:
    """The facts `draft_hold`, `review1` and `review2` of `head` (module docstring); `fell_back`: a task of the pull
    request fell back to the base's Review 2 model (ADR-1882 amendment of 2026-12-23,
    `agent_hub.agents.review2_fallback.for_pulls`), so a Review 2 of that model counts as well; `classes`: the switch
    `finding_classes` is on, so a v2 block counts `merge_blockers` in place of `blocks_merge` (ADR-2294); `records`:
    the switch `records_decide` is on, so no review comment releases a person's draft hold and the hold keeps its time
    for the Review 1 record of exactly the head (`draft_hold.held_since`, `Guarded.held_at`); `rules_at`: the tip of the
    base branch where the build knows it, at which the review rules bind (`guard_reviews.guard_reviews`, #4601)."""
    try:
        snap = snapshot_of(repo, pull)
    except ValueError:
        return Guarded("unavailable")
    # each only named where it says something, so a selection of another form (a test's) is asked as before
    named: dict[str, Any] = {"classes": True} if classes else {}
    if rules_at is not None:
        named["rules_at"] = rules_at
    try:
        try:
            raw = await read.items(f"/repos/{repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
        except GitHubAppError as error:
            if is_holding(error):
                raise
            reviews = guard_reviews.GuardReviews()
        else:
            reviews = await guard_reviews.guard_reviews(
                _getter(read),
                repo,
                head,
                snap,
                comments=[item for item in raw if isinstance(item, dict)],
                files=await _files(read, repo, number),
                guard_user_id=NO_GUARD,
                model=_model(repo, str(_base_ref(pull))),
                fallback=_fallback(repo, str(_base_ref(pull))) if fell_back else None,
                **named,
            )
    except guard_reviews.RateLimited as limited:
        raise cast(GitHubAppError, limited.__cause__) from None  # `_getter` raises it from the held read
    events = await _timeline(read, repo, number)
    if records:
        hold, held_at = draft_hold.held_since(events, guard_user_id=NO_GUARD, draft=snap.draft)
        return Guarded(
            hold,
            reviews.review1,
            reviews.review2,
            reviews.people,
            reviews.bodies,
            draft_hold.ready_hold(events),
            held_at,
            carried_review=reviews.carried_review,
        )
    hold = draft_hold.draft_hold(
        events,
        guard_user_id=NO_GUARD,
        draft=snap.draft,
        head=head,
        first_head=reviews.first_head,
        first_created_at=reviews.first_created_at,
    )
    return Guarded(
        hold,
        reviews.review1,
        reviews.review2,
        reviews.people,
        reviews.bodies,
        draft_hold.ready_hold(events),
        carried_review=reviews.carried_review,
    )


async def carried(
    read: GitHubRead, repo: str, pull: Mapping[str, Any], head: str, records: Sequence[visual_copy.Recorded]
) -> tuple[str, ...]:
    """The reviewed heads the visual baseline carry keeps for `head` by the hub's visual review records
    (`guard_reviews.visual_carried`, switch `records_decide`); none for a pull request out of the guard's form. A
    `read.HOLDING` code is re-raised."""
    try:
        snap = snapshot_of(repo, pull)
    except ValueError:
        return ()
    try:
        return await guard_reviews.visual_carried(_getter(read), repo, head, records, base_sha=snap.base_sha)
    except guard_reviews.RateLimited as limited:
        raise cast(GitHubAppError, limited.__cause__) from None  # `_getter` raises it from the held read


def _base_ref(pull: Mapping[str, Any]) -> object:
    base = pull.get("base")
    return base.get("ref") if isinstance(base, dict) else None
