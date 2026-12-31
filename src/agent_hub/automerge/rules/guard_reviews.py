"""The A38 guard's choice of the review comments that count for a head, for auto-merge (ADR-1316 P5).

The device read the facts `review1` and `review2` of auto-merge with the guard's own selection
(`agent_runner.github.automerge.guard_sync` calling `agent_cli.a38_guard`, `agent_cli.a38_review` and
`agent_cli.readme_only`). This module is the hub's copy of that reading on top of the verbatim copy of the guard's
selection (`guard_copy`), kept by `tests/platform/hub/automerge/rules/test_guard_reviews_parity.py`:

- **The guard's reads** (`head_committed_at`, `review_rules_bound`, `history_relation`, `covering_review_heads`): the
  guard's functions of the same name with its `api.request("GET", ...)` replaced by the hub's `get` (`Get`). A review
  of an older head is kept over commits that only change Markdown (CONTRIBUTING.md "Ready for review" point 2), never
  over another change (`stale`), and a head whose history does not read fails closed (`review ancestry unavailable`).
  The one other carry is the visual baseline carry of ADR-1525 (`visual_copy.cover`, run by `drive`): only approved
  screenshot baseline PNGs changed and a visual review of exactly the head approved each; its heads count for both
  runs of the merge (`judged`, `review2_of` with `carried`), a Markdown carry still for neither. While the switch
  `records_decide` is on the hub's visual review records decide instead of the comments (`visual_carried`).
- **Markdown only** (`markdown_only`): `readme_only.pull_markdown_and_guard_docs`'s first answer on the pull request's
  file list; an `n_a` second run of a Markdown-only change counts only then.
- **The facts** (`guard_reviews`): `guard_sync`'s part after the pull request was read, with the guard's selection
  functions and not its whole judgement of Ready: only the author's comments, never the guard's own user; no reduced
  review's cover (`a38_review._reduced_review_cover`, ADR-1193: a head that only merged the base keeps an older Review
  2 for Ready, never for a merge), so a Review 2 counts only for exactly the head (ADR-1153); `review2` by the review
  rule of every merge (`rules.review.review2_of`): `one_review_authors` waives no Review 2, and where the base names a
  `review2_model` only a Review 2 of that model counts.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_hub.automerge.rules import review as merge_review
from agent_hub.automerge.rules import visual_copy
from agent_hub.automerge.rules.guard_copy import (
    _SHA,
    MAX_FILES,
    ReviewError,
    _changes_after_are_markdown,
    _declared_sha,
    _record_review_comment,
    _second_run_selection,
    _utc,
    github_file_paths,
    is_markdown_path,
    looks_like_review,
    mixes_report_and_review,
    parse_review_block,
    select_review_comment,
)


def markdown_only(entries: Sequence[Mapping[str, Any]] | None) -> bool:
    """Whether the pull request changes only Markdown (`readme_only.pull_markdown_and_guard_docs`'s first answer):
    `entries` its file list, None when it did not read or reached GitHub's cap; an empty list is not."""
    if entries is None or len(entries) > MAX_FILES:
        return False
    paths = github_file_paths(entries)
    if paths is None or len(paths) > MAX_FILES or not paths:
        return False
    return all(is_markdown_path(path) for path in paths)


# -- the guard's reads, on the hub's answers of GitHub ---------------------------------------------------------------


VERDICTS_MAX = 4096
"""The blob verdicts `VERDICTS` holds at most, the least recently stored dropped first."""


class Verdicts(OrderedDict[str, bool]):
    """The PNG verdict of each baseline blob the visual carry read (`<repo>@<blob sha>` -> bool, no content), at most
    `VERDICTS_MAX`: the hub reads a blob without its ETag (E-67), so each read costs budget, and a blob SHA names its
    content, so its verdict never changes and a later build of the same head reads no blob again (ADR-1525)."""

    def __setitem__(self, key: str, value: bool) -> None:
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > VERDICTS_MAX:
            self.popitem(last=False)


VERDICTS = Verdicts()


class RateLimited(Exception):
    """Raised by a `Get` for GitHub's rate limit: passed on as the guard passes it on, never read as a failed read."""


Get = Callable[[str], Awaitable[tuple[int, Any]]]
"""`GET <path>` of GitHub's REST API as the guard's `api.request("GET", path)` answers it, awaited: the status and the
JSON. Any exception but `RateLimited` is a read that failed."""


async def head_committed_at(get: Get, repo: str, head: str) -> str | None:
    """Committer time of `head` (`a38_review._head_committed_at`). Missing or unreadable time fails closed."""
    if _SHA.fullmatch(head) is None:
        return None
    try:
        status, data = await get(f"/repos/{repo}/commits/{head}")
    except RateLimited:
        raise
    except Exception:
        return None
    if status != 200 or not isinstance(data, Mapping):
        return None
    commit = data.get("commit")
    committer = commit.get("committer") if isinstance(commit, Mapping) else None
    date = committer.get("date") if isinstance(committer, Mapping) else None
    if not isinstance(date, str) or _utc(date) is None:
        return None
    return date


async def review_rules_bound(get: Get, repo: str, base_sha: str) -> bool | None:  # noqa: PLR0911 - the guard's code
    """Whether the base revision has REVIEW.md (`a38_review.review_rules_bound`); None when that does not read."""
    if not isinstance(base_sha, str) or _SHA.fullmatch(base_sha) is None:
        return None
    try:
        status, _data = await get(f"/repos/{repo}/contents/REVIEW.md?ref={base_sha}")
    except RateLimited:
        raise
    except Exception:
        return None
    if status == 200:
        return True
    if status != 404:
        return None
    try:
        commit_status, commit_data = await get(f"/repos/{repo}/commits/{base_sha}")
    except RateLimited:
        raise
    except Exception:
        return None
    if commit_status == 200 and isinstance(commit_data, Mapping):
        return False
    return None


async def history_relation(get: Get, repo: str, earlier: str, later: str) -> tuple[str, Any]:  # noqa: PLR0911
    """How `later` stands relative to `earlier` (`a38_review._history_relation`): `descendant`, `same`, `other` or
    `unavailable`, with the compare's raw `files`."""
    if repo.count("/") != 1 or _SHA.fullmatch(earlier) is None or _SHA.fullmatch(later) is None:
        return "unavailable", None
    if earlier == later:
        return "same", None
    try:
        status, data = await get(f"/repos/{repo}/compare/{earlier}...{later}")
    except RateLimited:
        raise
    except Exception:
        return "unavailable", None
    if status == 404:
        return "other", None
    if status != 200 or not isinstance(data, Mapping):
        return "unavailable", None
    relation = data.get("status")
    files = data.get("files")
    if relation == "identical":
        return "same", files
    if relation == "ahead":
        behind = data.get("behind_by")
        if isinstance(behind, int) and not isinstance(behind, bool) and behind == 0:
            return "descendant", files
        return "unavailable", None
    if relation in {"behind", "diverged"}:
        return "other", None
    return "unavailable", None


async def drive(get: Get, steps: Generator[str, tuple[int, Any], str]) -> str:
    """Run a read plan of `visual_copy` with `get` (`a38_review.drive_sync`): a read that raises answers `(0, None)`,
    `RateLimited` is passed on."""
    try:
        path = next(steps)
        while True:
            try:
                answer: tuple[int, Any] = await get(path)
            except RateLimited:
                raise
            except Exception:
                answer = (0, None)
            path = steps.send(answer)
    except StopIteration as done:
        return str(done.value)


async def covering_review_heads(  # noqa: PLR0912 - the guard's code
    get: Get,
    repo: str,
    head: str,
    comments: Sequence[Mapping[str, Any]],
    *,
    base_sha: str,
    author_id: int,
    guard_user_id: int,
    visual: set[str] | None = None,
) -> tuple[dict[str, str], frozenset[str], frozenset[str]]:
    """Commit times of declared heads that still cover this pull request (`a38_review._covering_review_heads`):
    `(covered, unavailable, stale)`, `head` itself not included; a head the visual baseline carry keeps (ADR-1525) is
    also added to `visual` when given."""
    declared_shas: list[str] = []
    for comment in comments:
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if not isinstance(user, Mapping) or user.get("id") in {guard_user_id, None}:
            continue
        if user.get("id") != author_id:
            continue
        body = comment.get("body")
        text = body if isinstance(body, str) else None
        if mixes_report_and_review(text) or not looks_like_review(text) or text is None:
            continue
        declared = _declared_sha(text)
        if declared is None or declared == head or declared in declared_shas:
            continue
        declared_shas.append(declared)
    covered: dict[str, str] = {}
    unavailable: set[str] = set()
    stale: set[str] = set()
    for declared in declared_shas:
        to_head, files = await history_relation(get, repo, declared, head)
        if to_head == "other":
            continue
        if to_head not in {"descendant", "same"}:
            unavailable.add(declared)
            continue
        to_base, _base_files = await history_relation(get, repo, base_sha, declared)
        if to_base == "unavailable":
            unavailable.add(declared)
            continue
        if to_base != "descendant":
            continue
        named_at = await head_committed_at(get, repo, declared)
        if named_at is None:
            unavailable.add(declared)
            continue
        if to_head == "descendant":
            markdown_after = _changes_after_are_markdown(files)
            if markdown_after is None:
                unavailable.add(declared)
                continue
            if not markdown_after:
                carried = await drive(
                    get,
                    visual_copy.cover(
                        repo,
                        declared,
                        head,
                        files,
                        comments,
                        author_id=author_id,
                        guard_user_id=guard_user_id,
                        verdicts=VERDICTS,
                    ),
                )
                if carried == visual_copy.UNAVAILABLE:
                    unavailable.add(declared)
                    continue
                if carried != visual_copy.COVERED:
                    stale.add(declared)
                    continue
                if visual is not None:
                    visual.add(declared)
        covered[declared] = named_at
    return covered, frozenset(unavailable), frozenset(stale)


async def visual_carried(
    get: Get, repo: str, head: str, records: Sequence[visual_copy.Recorded], *, base_sha: str
) -> tuple[str, ...]:
    """The reviewed heads whose reviews the visual baseline carry keeps for `head` by the hub's visual review records
    (switch `records_decide`, docs/platform/pull-request-records.md, the kind `visual_review`): each reviewed head a
    record of `head` names, `head` a descendant of it and it a descendant of the pull request's base, and
    `visual_copy.cover_recorded` `COVERED` on the compare's files. A head whose reads fail is left out (fail closed)."""
    carried: list[str] = []
    for reviewed in dict.fromkeys(record.base for record in records if record.head == head):
        to_head, files = await history_relation(get, repo, reviewed, head)
        if to_head != "descendant":
            continue
        to_base, _base_files = await history_relation(get, repo, base_sha, reviewed)
        if to_base != "descendant":
            continue
        steps = visual_copy.cover_recorded(repo, reviewed, head, files, records, verdicts=VERDICTS)
        if await drive(get, steps) == visual_copy.COVERED:
            carried.append(reviewed)
    return tuple(carried)


# -- the facts of auto-merge -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    """What the guard reads of the pull request (`a38_guard.PullSnapshot`) that the facts need."""

    author_id: int
    head_sha: str
    base_sha: str


@dataclass(frozen=True)
class GuardReviews:
    """The review facts (`automerge.Guarded` without the merge account): `review1` and `review2` (`clean`, `defects`,
    `missing`), the people of the head (`people`: the author and the posters of the counted comments; None when they
    cannot be read), the head and time of the counted first run, which release a draft hold, and the texts of the
    counted first and second run (`bodies`, the hub's own: the class they confirm, `declared.confirmation`, ADR-1276
    correction of 2026-12-16; None where none counts). `carried_review`: one of the two counts only because the visual
    baseline carry keeps the head it names (`judged` with `carried`), so it is no review of exactly this head."""

    review1: str = "missing"
    review2: str = "missing"
    people: frozenset[int] | None = None
    first_head: str = ""
    first_created_at: str = ""
    bodies: tuple[str | None, str | None] = (None, None)
    carried_review: bool = False


def judged(comment: Mapping[str, Any] | None, head: str, carried: frozenset[str] = frozenset()) -> str:
    """A counted review comment judged for an automatic merge of `head` (`automerge.judged`): `clean`, `defects` or
    `missing`; it names `head` itself or a head of `carried`, whose reviews the visual baseline carry keeps
    (ADR-1525)."""
    if comment is None:
        return "missing"
    try:
        payload = parse_review_block(str(comment.get("body") or ""))
    except ReviewError:
        return "missing"
    named, defects = payload.get("head"), payload.get("defects")
    if not isinstance(named, str) or type(defects) is not int:
        return "missing"
    if named.lower() != head.lower() and named.lower() not in carried:
        return "missing"
    return "clean" if defects == 0 else "defects"


def review2_of(
    status: str,
    comment: Mapping[str, Any] | None,
    head: str,
    model: str | None = None,
    carried: frozenset[str] = frozenset(),
    *,
    fallback: str | None = None,
) -> str:
    """`review2` of the guard's choice of the newest second run (`automerge.review2_of`): the review rule of every
    merge, in the words of the facts - every word but `clean` and `defects` is `missing`; `fallback` as
    `merge_review.review2_of` takes it."""
    found = merge_review.review2_of(status, comment, model, head=head, carried=carried, fallback=fallback)
    return found if found in ("clean", "defects") else "missing"


def poster(comment: Mapping[str, Any]) -> int | None:
    """The GitHub user ID of a comment's poster (the device's former `automerge.poster`, removed by WP-29a; its copy
    is `tests/platform/hub/automerge/rules/device_original.py`)."""
    user = comment.get("user")
    ident = user.get("id") if isinstance(user, dict) else None
    return ident if type(ident) is int else None


def _body(comment: Mapping[str, Any] | None) -> str | None:
    """The text of a counted comment; None without one or without a text."""
    body = None if comment is None else comment.get("body")
    return body if isinstance(body, str) else None


def people_of(author_id: object, comments: Iterable[Mapping[str, Any] | None]) -> frozenset[int] | None:
    """The author and the posters of the counted review comments (the device's former `automerge.people_of`, removed
    by WP-29a; its copy is `tests/platform/hub/automerge/rules/device_original.py`); None when one of them names no
    user."""
    if type(author_id) is not int:
        return None
    found = {author_id}
    for comment in comments:
        if comment is None:
            continue
        ident = poster(comment)
        if ident is None:
            return None
        found.add(ident)
    return frozenset(found)


async def guard_reviews(
    get: Get,
    repo: str,
    head: str,
    snap: Snapshot,
    *,
    comments: Sequence[Mapping[str, Any]],
    files: Sequence[Mapping[str, Any]] | None,
    guard_user_id: int,
    model: str | None,
    fallback: str | None = None,
    classes: bool = False,
    rules_at: str | None = None,
) -> GuardReviews:
    """The review facts of `head` (`automerge.guard_sync` after the pull request was read; module docstring): the
    comments of the pull request, its file list (`markdown_only`) and GitHub's answers through `get`; `fallback` the
    model a Review 2 may name instead of `model` for a pull request whose task fell back (ADR-1882 amendment of
    2026-12-23); `classes` the switch `finding_classes` (ADR-2294: a v2 block counts `merge_blockers` in place of
    `blocks_merge`). `rules_at` the tip of the base branch: whether REVIEW.md binds is a matter of the base as it is
    now, and GitHub's `base.sha` does not follow the branch (#4601, as the device's gate judges it, ADR-871 section 7);
    None where the caller does not know the tip, then the base GitHub recorded. A tip without the file binds as the
    recorded base does: GitHub may answer `404` for a file of a commit it was just pushed, and that answer is kept, so
    it alone never lifts the rules. The history of the reviewed heads is compared with the recorded base either way:
    every commit of the pull request is after it. A failure of the copied code fails closed (`GuardReviews()`); only
    `RateLimited` is raised."""
    try:
        rules_bound = await review_rules_bound(get, repo, rules_at or snap.base_sha)
        if rules_bound is False and rules_at not in (None, snap.base_sha):
            rules_bound = await review_rules_bound(get, repo, snap.base_sha)
        committed_at = await head_committed_at(get, repo, head)
        if rules_bound is None or committed_at is None or snap.head_sha != head:
            return GuardReviews()
        visual: set[str] = set()
        covered, unread, stale = await covering_review_heads(
            get,
            repo,
            head,
            comments,
            base_sha=snap.base_sha,
            author_id=snap.author_id,
            guard_user_id=guard_user_id,
            visual=visual,
        )
        carried = frozenset(found.lower() for found in visual)
        covered[head] = committed_at
        args: dict[str, Any] = {
            "author_id": snap.author_id,
            "guard_user_id": guard_user_id,
            "committed_at": committed_at,
            "head": head,
            "markdown_only": markdown_only(files),
            "rules_bound": rules_bound,
            "covered_at": covered,
            "ancestry_unavailable": unread,
            "stale_heads": stale,
            "classes": classes,
        }
        first, _reasons = select_review_comment(comments, **args)
        status, second = _second_run_selection(comments, **args)
        record: dict[str, Any] = {}
        if first is not None:
            _record_review_comment(record, "first", first)
        return GuardReviews(
            judged(first, head, carried),
            review2_of(status, second, head, model, carried, fallback=fallback),
            people_of(snap.author_id, (first, second)),
            record.get("first_head", ""),
            record.get("first_created_at", ""),
            (_body(first), _body(second)),
            any(judged(found, head, carried) != judged(found, head) for found in (first, second)),
        )
    except RateLimited:
        raise
    except Exception:  # fail closed, as the device does on an answer the guard's code does not expect
        return GuardReviews()
