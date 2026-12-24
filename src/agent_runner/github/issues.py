"""Executors of the issue operation types (KOR-25; 05-runner.md section 12.1, 03-api.md section 9,
`contracts/ops/objects.json`): REST with the task's GitHub identity (ADR-636), one GitHub page per listing
(`github.list_issues`: as many as it takes to fill a page of issues, bounded).

- `github.list_issues`: `per_page` and `page` count **issues** (HOT-09). GitHub lists pull requests among the issues
  of `GET /repos/{r}/issues` and cannot leave them out, so the executor reads that list from its start in GitHub pages
  of `SCAN_PER_PAGE` (`state`, `sort`, `direction`, `labels` passed on; defaults `open`, `created`, `desc`, 30, 1),
  skips the entries with a `pull_request` key and answers the issues `(page-1)*per_page` up to `page*per_page` of
  what is left. A page is empty only when there are no (further) issues; paging with `next_page` lists every issue
  once (as long as the list does not change meanwhile). `next_page` is `page + 1` while another issue follows (it
  reads on until it sees one or the list ends; a complete page at the flood limit names the next page as well). Flood
  limit: at most `SCAN_PAGES` GitHub pages per operation; a page that needs more is answered with what was found,
  `truncated: true`, `next_page: null` and a `note` that says how to go on (filter by labels or state, or turn the
  order around with `direction`). A page that does not fit the result budget loses its last issues (`pages.fit`); it
  gets a `note` as well (ask for a smaller `per_page`), since `next_page` goes on after them.
- `github.get_issue`: `GET /repos/{r}/issues/{n}` and one page of `GET /repos/{r}/issues/{n}/comments` (oldest
  first; default 100 per page); `pull_request` tells that the number is a pull request, `comments_total` is GitHub's
  comment count. The result stays within what a session reads in one answer (`pulls.RESULT_BUDGET`, 48 KiB of body
  JSON): the body is cut first, to a part of at least one character that `body_next_offset` continues (not
  `truncated`), then the newest comments of the page are left out (`truncated`) - the last one is cut instead, so a
  page of one comment always shows it -, then the title (`pulls.fit`). On a page of several whose comments were left
  out or cut the `note` (`comment_note`) names the first such comment and the page's last one by their number in the
  issue, which is the `comments_page` of a page of one. A page of one comment (`comments_per_page` 1) answers
  `comment_offset` and `comment_next_offset`: its text starts at `comment_offset` and a cut one goes on there (not
  `truncated`), so a comment longer than an answer is read whole. A guest without `guest_features.READABLE` gets the
  former order (comments before the body, the body cut with `truncated`) and no `comment_offset` (`pulls.readable`).
  `body_offset` starts the body at that character; above 0 the answer continues the body only and reads no comments
  (one GitHub request, `comments` empty, `comments_next_page` null).
- `github.create_issue`: `POST /repos/{r}/issues {title, body?, labels?}` -> `{number, url, id}` (duplicates are held
  off by the dedupe tag of the registration: repo, sha256 of title and body).
- `github.update_issue`: `GET /repos/{r}/issues/{n}` first - a number that belongs to a pull request takes `state`
  alone: it closes or reopens the pull request through the issue route, as GitHub does on its own page; any other
  field there is `not_found` with `PULL_REQUEST` and nothing is changed (a pull request's title, text, labels and draft
  state are `github.update_pull_request`'s) -, then `PATCH /repos/{r}/issues/{n}` with exactly the given fields among
  `state`, `state_reason`, `title`, `body`, `labels` (the formal checks require one of them and `state_reason` only
  with `state`) -> the issue's `{number, url, state, state_reason, title, labels}` after the change (the result has no
  `truncated`: a title beyond 1024 characters is cut silently).

Every entry is built from the fields the contract allows: titles beyond 1024 and texts beyond 262144 characters are
cut, labels and assignees that do not fit are left out, an unknown `state_reason` becomes `null` - each sets
`truncated`; an issue of a list that does not fit at all is left out (`truncated`, it still takes its place in the
page count), the single issue of `get_issue`,
`create_issue` and `update_issue` that does not fit is `upstream_error`. `404` is `not_found`, `410` (issues disabled
in the repository) `not_found` with "Issues are disabled in this repository." (`ops.failure`).
"""

from __future__ import annotations

import re
from typing import Any

from agent_runner.github import ops, pages
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.pulls import MAX_TEXT, MAX_TITLE, comment_entry, cut, fit, follow, readable, window
from agent_runner.operations import notice_record
from agent_runner.operations.extensions import OperationContext, OperationFailed

STATES = frozenset({"open", "closed"})
STATE_REASONS = frozenset({"completed", "not_planned", "reopened", "duplicate"})
MAX_LABELS = 100
MAX_ASSIGNEES = 100
SCAN_PER_PAGE = 100
"""GitHub's largest page: the executor reads the raw list in pages of this size."""
SCAN_PAGES = 10
"""GitHub pages `github.list_issues` reads at most per operation (flood limit, HOT-09)."""
FIT_NOTE = (
    "The page was too large for one result and its last issues were left out; ask for this page again with a "
    "smaller per_page to see them."
)
COMMENTS_NOTE = (
    "The comments of this page were too large for one answer: from its comment {first} of the issue on they were cut "
    "or left out. Read comments {first} to {last} one by one with comments_per_page 1 and comments_page {first} to "
    "{last}; a long comment goes on with comment_offset."
)
"""The `note` of a page of `github.get_issue` whose comments were left out or cut (`comment_note`): GitHub numbers the
pages by `comments_per_page`, so with a page of one the page number is the comment's number in the issue; the formal
checks admit every such page (`pages.MAX_COMMENT_DEPTH`)."""
WIDEST_PAGE = pages.MAX_COMMENT_DEPTH
"""The highest comment number a page can name: `get_issue` fits the answer with the note at its widest before it names
the real numbers, so the real note always fits."""
SCAN_NOTE = (
    "Only the first {rows} entries of the list (issues and pull requests together) were read. To reach issues "
    "beyond them, filter by labels or state, or turn the order around with direction."
)
MAX_COUNT = 9_007_199_254_740_991
ANY_TEXT = re.compile(r"^.*$", re.S)
UPDATE_FIELDS = notice_record.ISSUE_FIELDS
"""The fields the update writes; the rule of a `notice` (`notice_record.fits`) reads the same tuple."""
PULL_REQUEST = (
    "The number is a pull request, not an issue: github.update_issue only closes or reopens it (state alone, without"
    " state_reason); change its title, text, labels or draft state with github.update_pull_request."
)
PULL_FIELDS = ["state"]
"""The only field of `github.update_issue` on a pull request's number: closing or reopening it."""


def _count(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_COUNT:
        raise ops.invalid()
    return value


def _state(value: object) -> str:
    if value not in STATES:
        raise ops.invalid()
    return str(value)


def _reason(value: object) -> tuple[str | None, bool]:
    """GitHub's `state_reason`: a known value, `null`, or an unknown value as `null` (cut)."""
    if value is None or value in STATE_REASONS:
        return (None if value is None else str(value)), False
    return None, True


def label_names(value: object) -> tuple[list[str], bool]:
    """Label names of label objects (or plain names); names outside 1-100 characters are left out (cut)."""
    if not isinstance(value, list):
        raise ops.invalid()
    names: list[str] = []
    shortened = False
    for item in value:
        name = item.get("name") if isinstance(item, dict) else item
        if not isinstance(name, str) or not 1 <= len(name) <= 100 or len(names) >= MAX_LABELS:
            shortened = True
            continue
        names.append(name)
    return names, shortened


def _assignees(value: object) -> tuple[list[str], bool]:
    if not isinstance(value, list):
        raise ops.invalid()
    logins: list[str] = []
    shortened = False
    for item in value:
        login = item.get("login") if isinstance(item, dict) else None
        if not isinstance(login, str) or not ops.LOGIN_RE.fullmatch(login) or len(logins) >= MAX_ASSIGNEES:
            shortened = True
            continue
        logins.append(login)
    return logins, shortened


def _closed_at(value: object) -> str | None:
    return None if value is None else ops.text(value, ops.TIME_RE)


def fields(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """The issue fields every issue result shares, and whether something was cut; `GitHubError` when the issue does
    not fit the contract."""
    title, cut_title = cut(ops.text(data.get("title"), ANY_TEXT), MAX_TITLE)
    reason, cut_reason = _reason(data.get("state_reason"))
    labels, cut_labels = label_names(data.get("labels"))
    assignees, cut_assignees = _assignees(data.get("assignees", []))
    found = {
        "number": ops.integer(data.get("number"), ops.MAX_NUMBER),
        "title": title,
        "state": _state(data.get("state")),
        "state_reason": reason,
        "author": ops.text(ops.obj(data.get("user")).get("login"), ops.LOGIN_RE),
        "labels": labels,
        "assignees": assignees,
        "created_at": ops.text(data.get("created_at"), ops.TIME_RE),
        "updated_at": ops.text(data.get("updated_at"), ops.TIME_RE),
        "closed_at": _closed_at(data.get("closed_at")),
        "url": ops.text(data.get("html_url"), ops.URL_RE),
    }
    return found, cut_title or cut_reason or cut_labels or cut_assignees


def _listed(item: object) -> tuple[dict[str, Any], bool] | None:
    try:
        data = ops.obj(item)
        found, shortened = fields(data)
        found["comments"] = _count(data.get("comments"))
    except GitHubError:
        return None
    return found, shortened


async def list_issues(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    per_page, page = int(params.get("per_page", 30)), int(params.get("page", 1))
    query: dict[str, str | int] = {
        "state": str(params.get("state", "open")),
        "sort": str(params.get("sort", "created")),
        "direction": str(params.get("direction", "desc")),
        "per_page": SCAN_PER_PAGE,
        "page": 1,
    }
    if params.get("labels"):
        query["labels"] = ",".join(str(name) for name in params["labels"])
    first, end = (page - 1) * per_page, page * per_page
    issues: list[dict[str, Any]] = []
    truncated = False
    seen = 0  # issues of the list before the current entry
    more: bool | None = None  # another issue follows the page (None: not known yet)
    for _read in range(SCAN_PAGES):
        answer = await client.request("GET", f"/repos/{params['repo']}/issues", params=query)
        for item in pages.rows(answer):
            if isinstance(item, dict) and "pull_request" in item:
                continue
            index, seen = seen, seen + 1
            if index >= end:
                more = True
                break
            if index < first:
                continue
            made = _listed(item)
            if made is None:
                truncated = True
                continue
            issues.append(made[0])
            truncated = truncated or made[1]
        following = pages.next_page(answer.headers)
        if more or following is None:
            more = bool(more)
            break
        query["page"] = following
    result: dict[str, Any] = {"issues": issues, "next_page": None, "truncated": truncated}
    if more is None and seen < end:
        # the flood limit ended the reading before the page was complete
        result["truncated"] = True
        result["note"] = SCAN_NOTE.format(rows=SCAN_PAGES * SCAN_PER_PAGE)
    elif more is not False and page < pages.MAX_PAGE:
        result["next_page"] = page + 1
    listed = len(issues)
    pages.fit(result, "issues")
    if len(issues) < listed:
        result["note"] = FIT_NOTE
    return result


async def get_issue(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    repo, number = str(params["repo"]), int(params["number"])
    issue = ops.obj((await client.request("GET", f"/repos/{repo}/issues/{number}")).data)
    result, truncated = fields(issue)
    text = issue.get("body")
    body: str | None = None
    if isinstance(text, str):
        body, cut_body = cut(text, MAX_TEXT)
        truncated = truncated or cut_body
    offset = int(params.get("body_offset", 0))
    per_page = int(params.get("comments_per_page", 100))
    comments: list[dict[str, Any]] = []
    positions: list[int] = []  # the place of each kept comment on GitHub's page, malformed entries counted too
    rows = 0
    next_page: int | None = None
    current = await readable(ctx)
    # the last page an answer may name: by depth for a guest with `READABLE`, the former 1000 for an older one, whose
    # contract refuses a `comments_next_page` above it
    highest = pages.MAX_COMMENT_DEPTH // per_page if current else pages.MAX_PAGE
    if offset == 0:  # a continuation of the body reads no comments (module docstring)
        query = {"per_page": per_page, "page": int(params.get("comments_page", 1))}
        answer = await client.request("GET", f"/repos/{repo}/issues/{number}/comments", params=query)
        found = pages.rows(answer)
        rows = len(found)
        for position, item in enumerate(found):
            made = comment_entry(item)
            if made is None:
                truncated = True
                continue
            comments.append(made[0])
            positions.append(position)
            truncated = truncated or made[1]
        next_page = pages.next_page(answer.headers, highest)
    result.update(
        body=window(body, offset),
        pull_request="pull_request" in issue,
        comments_total=_count(issue.get("comments")),
        comments=comments,
        comments_next_page=next_page,
        truncated=truncated,
        body_offset=offset,
        body_next_offset=MAX_TEXT,  # its widest value while `fit` measures (`follow` sets it)
    )
    single = current and offset == 0 and per_page == 1
    whole = comments[0]["body"] if single and comments else None
    if single:  # a page of one comment: its text from `comment_offset` on, continued by `comment_next_offset`
        start = int(params.get("comment_offset", 0))
        if whole is not None:
            comments[0] = {**comments[0], "body": whole[start:]}
        result.update(comment_offset=start, comment_next_offset=MAX_TEXT)
    keys = ("body", "comments", "title") if current else ("comments", "body", "title")
    continued = "body" if current else None
    listed = [comment["body"] for comment in comments]
    fit(result, keys, continued, single)
    # a left-out comment, or the kept last one cut on a page of several: pages of one read them (`comment_offset`)
    page = int(params.get("comments_page", 1))
    if per_page != 1 and comment_note(comments, listed, positions, rows, page=page, per_page=per_page) is not None:
        result["note"] = COMMENTS_NOTE.format(first=WIDEST_PAGE, last=WIDEST_PAGE)
        fit(result, keys, continued, single)  # room for the note at its widest
        result["note"] = comment_note(comments, listed, positions, rows, page=page, per_page=per_page)
    if single:
        end = result["comment_offset"] + (len(comments[0]["body"]) if comments else 0)
        result["comment_next_offset"] = end if whole is not None and end < len(whole) else None
    return follow(result, body)


def comment_note(
    kept: list[dict[str, Any]], listed: list[str], positions: list[int], rows: int, *, page: int, per_page: int
) -> str | None:
    """`COMMENTS_NOTE` with the numbers of the first comment of page `page` that was cut or left out and of the
    page's last entry, or None when the page is whole. `kept` are the comments the answer holds, `listed` the texts of
    the comments the page had, `positions` their places among the `rows` entries of GitHub's page: an entry that is
    no comment of the contract (`comment_entry`, for example one whose author is gone) still takes its place, so the
    numbers are GitHub's."""
    cut_last = bool(kept) and kept[-1]["body"] != listed[len(kept) - 1]
    if len(kept) == len(listed) and not cut_last:
        return None
    first_index = len(kept) - 1 if cut_last else len(kept)
    before = (page - 1) * per_page
    return COMMENTS_NOTE.format(first=before + positions[first_index] + 1, last=before + rows)


async def create_issue(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    body: dict[str, object] = {"title": params["title"]}
    for name in ("body", "labels"):
        if name in params:
            body[name] = params[name]
    data = ops.obj((await client.request("POST", f"/repos/{params['repo']}/issues", body=body)).data)
    return {
        "number": ops.integer(data.get("number"), ops.MAX_NUMBER),
        "url": ops.text(data.get("html_url"), ops.URL_RE),
        "id": ops.integer(data.get("id")),
    }


async def update_issue(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    repo, number = str(params["repo"]), int(params["number"])
    current = ops.obj((await client.request("GET", f"/repos/{repo}/issues/{number}")).data)
    body = {name: params[name] for name in UPDATE_FIELDS if name in params}
    if "pull_request" in current and list(body) != PULL_FIELDS:
        raise OperationFailed("not_found", message=PULL_REQUEST)
    data = ops.obj((await client.request("PATCH", f"/repos/{repo}/issues/{number}", body=body)).data)
    found, _cut = fields(data)  # the result contract has no `truncated`: a title beyond 1024 characters is only cut
    result = {name: found[name] for name in ("number", "url", "state", "state_reason", "title", "labels")}
    return {**result, **notice_record.result(getattr(ctx.operation, "checked", None))}


execute_list = ops.executor(list_issues)
execute_get = ops.executor(get_issue)
execute_create = ops.executor(create_issue)
execute_update = ops.executor(update_issue)
