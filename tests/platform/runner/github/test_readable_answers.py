"""Readable GitHub answers (incident of 2026-12-18, task 01a27edc): a full answer of `github.get_issue` and
`github.get_pull_request` fits what a session reads in one tool answer (`pulls.RESULT_BUDGET`), and a long body is
continued with `body_offset` instead of being cut away. Before, the full answer of a large pull request came back with
up to 200 KiB, which the session's agent put into a file the session may not read; the session then read the text
unauthenticated from its work VM, ran into GitHub's limit of 60 requests an hour per address and waited half an hour.

The tests run offline against a mocked GitHub that counts the requests with and without a token and holds an
authenticated token's hourly quota. They prove that sessions reading the same long text at once each get all of it
in readable parts, with the task's token on every request, and that a continuation costs exactly one GitHub
request."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.crypto.encoding import body_json
from agent_runner.github import app, issues, pages, pulls
from agent_runner.github.client import GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed, OperationContext
from agent_runner.subagents import guest_features

from ..credentials.kit import ALICE, Env, github_body, kit_env, make_record
from .test_executors import SCHEMAS, context_for, execute

SESSIONS = 12
"""Sessions that read the same pull request's text at once (the review lanes and fixers of one task and others)."""
UNAUTHENTICATED_LIMIT = 60
"""GitHub's requests an hour of an address without a token: the limit the incident's work VM ran into (the double
refuses beyond it; the platform path makes no such request)."""
TOKEN_QUOTA = 5000
"""GitHub's requests an hour of an authenticated token."""

# A long pull request text (150,000 characters, more than three answers): mixed prose, markdown, code, escapes and
# characters of two and four bytes, so a part boundary may fall anywhere.
SECTION = (
    "## Production impact\n- Running processes: the gate waits for the approval (äöü \U0001f511).\n"
    "```ts\nconst keyWaits = (fingerprint: string) => own.some((k) => k.fingerprint === fingerprint);\n```\n"
    '| case | wallet | result |\n|---|---|---|\n| 9423 | 9424 | HardwareKeyProofRequired "quoted" \\ back |\n'
)
LONG_TEXT = (SECTION * 600)[:150_000]
assert len(LONG_TEXT) == 150_000


@dataclass
class Budget:
    """GitHub's limits as the mocked transport keeps them, and what it answered."""

    token_left: int = TOKEN_QUOTA
    address_left: int = UNAUTHENTICATED_LIMIT
    authenticated: int = 0
    unauthenticated: int = 0
    paths: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def take(self, request: httpx.Request) -> httpx.Response | None:
        """Count the request against its limit; the answer GitHub gives when that limit is spent, else None."""
        with self.lock:
            self.paths.append(f"{request.method} {request.url.path}")
            if request.headers.get("authorization"):
                self.authenticated += 1
                self.token_left -= 1
                spent = self.token_left < 0
            else:
                self.unauthenticated += 1
                self.address_left -= 1
                spent = self.address_left < 0
        if not spent:
            return None
        headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"}
        return httpx.Response(403, json={"message": "API rate limit exceeded"}, headers=headers)


def pull_answer(body: str) -> dict[str, Any]:
    return {
        "number": 2171,
        "title": "Staff hardware key approval",
        "body": body,
        "state": "open",
        "draft": True,
        "mergeable": None,  # GitHub still computes it
        "head": {"ref": "feat/staff-hardware-key-approval", "sha": "1" * 40},
        "base": {"ref": "develop", "sha": "2" * 40},
        "html_url": "https://github.com/o/app/pull/2171",
    }


def issue_answer(body: str, comments: int) -> dict[str, Any]:
    return {
        "number": 2171,
        "title": "Staff hardware key approval",
        "state": "open",
        "state_reason": None,
        "user": {"login": "octo-user"},
        "labels": [],
        "assignees": [],
        "comments": comments,
        "created_at": "2026-12-16T12:41:30Z",
        "updated_at": "2026-12-18T18:27:31Z",
        "closed_at": None,
        "html_url": "https://github.com/o/app/pull/2171",
        "pull_request": {"url": "https://api.github.com/repos/o/app/pulls/2171"},
        "body": body,
    }


def review_comments(count: int, size: int) -> list[dict[str, Any]]:
    """Review comments as long as the incident's (A38 review comments of 10,000 and more characters)."""
    return [
        {
            "id": n,
            "user": {"login": "reviewer"},
            "body": f"Review {n}: " + "r" * size,
            "created_at": "2026-12-18T18:00:00Z",
        }
        for n in range(1, count + 1)
    ]


def github_double(
    budget: Budget, body: str, comments: list[dict[str, Any]]
) -> Callable[[httpx.Request], httpx.Response]:
    def handle(request: httpx.Request) -> httpx.Response:
        refused = budget.take(request)
        if refused is not None:
            return refused
        path = request.url.path
        if path.endswith("/comments"):
            per, page = int(request.url.params.get("per_page", 30)), int(request.url.params.get("page", 1))
            more = page * per < len(comments)
            link = {"link": f'<https://api.mock{path}?per_page={per}&page={page + 1}>; rel="next"'} if more else {}
            return httpx.Response(200, json=comments[(page - 1) * per : page * per], headers=link)
        if path.endswith("/files"):
            return httpx.Response(200, json=[])
        if "/pulls/" in path:
            return httpx.Response(200, json=pull_answer(body))
        return httpx.Response(200, json=issue_answer(body, len(comments)))

    return handle


@asynccontextmanager
async def mocked(dsn: str, handle: Callable[[httpx.Request], httpx.Response]) -> AsyncIterator[Env]:
    async with kit_env(dsn, github_url="https://api.mock") as env:
        env.context.github_options = GitHubOptions(transport=httpx.MockTransport(handle))
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await env.add_ck()
        yield env


async def read_all(env: Env, op_type: str, params: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Read the whole body the way a session does: from offset 0, then on with each answer's `body_next_offset`;
    every answer is checked against the contract (`execute`) and against the budget of one session answer."""
    parts: list[str] = []
    answers: list[dict[str, Any]] = []
    offset = 0
    while True:
        answer = await execute(env, op_type, {**params, "body_offset": offset} if offset else params)
        assert len(body_json(answer)) <= pulls.RESULT_BUDGET
        assert answer["body_offset"] == offset
        answers.append(answer)
        parts.append(answer["body"])
        following = answer["body_next_offset"]
        if following is None:
            return "".join(parts), answers
        assert following == offset + len(answer["body"]) > offset  # every answer reads on: no session loops
        offset = following


ISSUE = {"repo": "o/app", "number": 2171}
FULL_PULL = {"repo": "o/app", "number": 2171, "brief": False}


def test_the_incident_text_comes_whole_in_readable_parts(store_dsn: str) -> None:
    """The text and the review comments of the incident: each answer fits a session's answer, the parts give the text
    byte for byte, nothing is `truncated`, the first answer keeps its comments, and each continuation is one request."""
    budget = Budget()
    comments = review_comments(3, 2_000)

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, LONG_TEXT, comments)) as env:
            text, answers = await read_all(env, "github.get_issue", ISSUE)
            assert text == LONG_TEXT
            assert len(answers) > 1
            assert all(answer["truncated"] is False for answer in answers)
            assert [c["id"] for c in answers[0]["comments"]] == [1, 2, 3]
            assert all(answer["comments"] == [] and answer["comments_next_page"] is None for answer in answers[1:])
            # one request for the issue and one for its comments, then one per continuation
            assert budget.paths == [
                "GET /repos/o/app/issues/2171",
                "GET /repos/o/app/issues/2171/comments",
                *["GET /repos/o/app/issues/2171"] * (len(answers) - 1),
            ]

            budget.paths.clear()
            text, answers = await read_all(env, "github.get_pull_request", FULL_PULL)
            assert text == LONG_TEXT
            assert all(answer["truncated"] is False for answer in answers)
            # every answer reads the pull request once, also while `mergeable` is null; a continuation reads no files,
            # comments or patches
            assert all(answer["files"] == [] and answer["comments"] == [] for answer in answers[1:])
            assert answers[0]["mergeable"] is None
            first = ["GET /repos/o/app/pulls/2171", "GET /repos/o/app/pulls/2171/files"]
            first.append("GET /repos/o/app/issues/2171/comments")
            assert budget.paths == [*first, *["GET /repos/o/app/pulls/2171"] * (len(answers) - 1)]
            assert budget.unauthenticated == 0

    asyncio.run(main())


def test_concurrent_sessions_each_read_the_whole_text_on_the_authenticated_path(store_dsn: str) -> None:
    """`SESSIONS` sessions read the same long text at once. Each gets all of it, every request carries the task's
    token, and the requests are exactly one per part and one for the comments per session."""
    budget = Budget()
    comments = review_comments(4, 12_000)

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, LONG_TEXT, comments)) as env:
            reads = await asyncio.gather(*(read_all(env, "github.get_issue", ISSUE) for _ in range(SESSIONS)))
            for text, answers in reads:
                assert text == LONG_TEXT
                assert all(len(body_json(answer)) <= pulls.RESULT_BUDGET for answer in answers)
            per_session = len(reads[0][1]) + 1  # the parts, and the comments with the first one
            assert budget.authenticated == SESSIONS * per_session
            assert budget.unauthenticated == 0
            assert budget.token_left == TOKEN_QUOTA - SESSIONS * per_session > 0

    asyncio.run(main())


async def read_comment(env: Env, page: int) -> tuple[str, list[dict[str, Any]]]:
    """Read the one comment of page `page` of one whole: from `comment_offset` 0 on with each `comment_next_offset`."""
    parts: list[str] = []
    answers: list[dict[str, Any]] = []
    start = 0
    while True:
        params = {**ISSUE, "comments_per_page": 1, "comments_page": page, "comment_offset": start}
        checks.BETWEEN["github.get_issue"](params)
        answer = await execute(env, "github.get_issue", params)
        assert len(body_json(answer)) <= pulls.RESULT_BUDGET
        assert (answer["comment_offset"], answer["truncated"], "note" in answer) == (start, False, False)
        answers.append(answer)
        parts.append(answer["comments"][0]["body"])
        following = answer["comment_next_offset"]
        if following is None:
            return "".join(parts), answers
        assert following == start + len(answer["comments"][0]["body"]) > start
        start = following


def test_a_comment_longer_than_an_answer_is_read_whole_in_parts(store_dsn: str) -> None:
    """GitHub allows 65,536 characters per comment, more than one answer holds. The last comment of a page is cut
    instead of left out; on a page of one comment it goes on with `comment_offset`, so every comment is read whole,
    and with characters of four bytes each part still fills the answer (the cut is measured in bytes)."""
    budget = Budget()
    ascii_comment = "Review 1: " + "r" * 65_526
    emoji_comment = "\U0001f511" * 65_536
    comments = [
        {"id": 1, "user": {"login": "reviewer"}, "body": ascii_comment, "created_at": "2026-12-18T18:00:00Z"},
        {"id": 2, "user": {"login": "reviewer"}, "body": emoji_comment, "created_at": "2026-12-18T18:00:00Z"},
    ]

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, "Short text.", comments)) as env:
            for page, whole in ((1, ascii_comment), (2, emoji_comment)):
                text, answers = await read_comment(env, page)
                assert text == whole
                # every part but the last fills the answer to within one character (and the shorter next offsets)
                for answer in answers[:-1]:
                    assert len(body_json(answer)) > pulls.RESULT_BUDGET - 16
                assert len(answers) <= -(-len(body_json(whole)) // (pulls.RESULT_BUDGET - 2048))
            # a page of several: the newest comments are left out with a note, the last one cut (`truncated`)
            both = await execute(env, "github.get_issue", ISSUE)
            assert ([c["id"] for c in both["comments"]], "note" in both, both["truncated"]) == ([1], True, True)
            assert "comment_offset" not in both
            pull = await execute(env, "github.get_pull_request", FULL_PULL)
            assert ([c["id"] for c in pull["comments"]], pull["truncated"]) == ([1], True)
            assert len(body_json(pull)) <= pulls.RESULT_BUDGET

    asyncio.run(main())


def test_a_comment_is_never_cut_to_nothing() -> None:
    """Many files after a long comment: the comment keeps at least one character and the files give way."""
    result: dict[str, Any] = {
        "title": "t",
        "body": "b",
        "comments": [{"id": 1, "author": "u", "body": "c" * 60_000, "created_at": "2026-01-01T00:00:00Z"}],
        "files": [{"path": f"f{n}.txt", "status": "added", "additions": 1, "deletions": 0} for n in range(3000)],
        "truncated": False,
    }
    pulls.fit(result, pulls.PULL_KEYS, continued="body")
    assert len(body_json(result)) <= pulls.RESULT_BUDGET
    assert result["comments"][0]["body"] == "c"
    assert 0 < len(result["files"]) < 3000
    assert result["truncated"] is True


def test_a_result_without_a_body_gives_way_in_its_comment() -> None:
    """A null body has nothing to cut: the one long comment gives way instead, to the budget."""
    result: dict[str, Any] = {
        "title": "t",
        "body": None,
        "comments": [{"id": 1, "author": "u", "body": "c" * 60_000, "created_at": "2026-01-01T00:00:00Z"}],
        "files": [],
        "truncated": False,
    }
    used = pulls.fit(result, pulls.PULL_KEYS, continued="body")
    assert used == len(body_json(result)) <= pulls.RESULT_BUDGET
    assert result["body"] is None
    assert 1 < len(result["comments"][0]["body"]) < 60_000
    assert (result["files"], result["title"], result["truncated"]) == ([], "t", True)


@pytest.mark.parametrize("comment_continued", [False, True])
def test_a_result_still_too_large_after_every_key_returns_its_size(comment_continued: bool) -> None:
    """A field `fit` does not cut keeps the result above the budget: every key is cut as far as it goes - the body of
    one character stays, the comments down to the last one of one character, every file, the title to nothing - and
    `fit` returns the size it reached."""
    result: dict[str, Any] = {
        "title": "t" * 500,
        "body": "b",
        "comments": [
            {"id": n, "author": "u", "body": "c" * 2_000, "created_at": "2026-01-01T00:00:00Z"} for n in (1, 2)
        ],
        "files": [{"path": f"f{n}.txt", "status": "added", "additions": 1, "deletions": 0} for n in range(3)],
        "url": "u" * 60_000,
        "truncated": False,
    }
    used = pulls.fit(result, pulls.PULL_KEYS, continued="body", comment_continued=comment_continued)
    assert used == len(body_json(result)) > pulls.RESULT_BUDGET
    assert (result["body"], [c["body"] for c in result["comments"]]) == ("b", ["c"])
    assert (result["files"], result["title"], result["truncated"]) == ([], "", True)


def test_a_brief_answer_needs_brief_true_or_no_body_offset() -> None:
    """`brief` true, or absent without `body_offset`, reads the brief answer and its token scope (`app.BRIEF`); `brief`
    false or a `body_offset` reads the full answer."""
    base = {"repo": "o/app", "number": 1}
    for params, brief in (
        ({}, True),
        ({"brief": True}, True),
        ({"brief": False}, False),
        ({"body_offset": 0}, False),
        ({"brief": False, "body_offset": 5}, False),
    ):
        assert app.brief_read({**base, **params}) is brief
        assert app.reads_of("github.get_pull_request", {**base, **params}) == (app.BRIEF if brief else frozenset())


def test_a_cut_last_comment_of_a_page_of_several_says_how_to_read_it(store_dsn: str) -> None:
    """One comment longer than an answer on a page of the default size: it is cut, `truncated`, and the note points to
    a page of one with `comment_offset`, which reads it whole."""
    comment = "Review 1: " + "r" * 99_990
    comments = [{"id": 1, "user": {"login": "reviewer"}, "body": comment, "created_at": "2026-12-18T18:00:00Z"}]

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", comments)) as env:
            page = await execute(env, "github.get_issue", ISSUE)
            assert len(body_json(page)) <= pulls.RESULT_BUDGET
            assert [c["id"] for c in page["comments"]] == [1]
            assert 1 < len(page["comments"][0]["body"]) < len(comment)
            assert (page["truncated"], page.get("note")) == (True, issues.COMMENTS_NOTE.format(first=1, last=1))
            text, answers = await read_comment(env, 1)
            assert text == comment
            assert len(answers) > 1

    asyncio.run(main())


def test_the_note_of_a_later_page_names_the_comments_by_their_number(store_dsn: str) -> None:
    """GitHub numbers pages by `comments_per_page`: the note of page 2 of 100 names comment 101, and page 101 of one
    reads exactly that comment whole - not comment 2."""
    long_comment = "Review 101: " + "r" * 99_988
    comments = review_comments(100, 10)
    comments.append(
        {"id": 101, "user": {"login": "reviewer"}, "body": long_comment, "created_at": "2026-12-18T18:00:00Z"}
    )

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", comments)) as env:
            second = await execute(env, "github.get_issue", {**ISSUE, "comments_page": 2})
            assert len(body_json(second)) <= pulls.RESULT_BUDGET
            assert [c["id"] for c in second["comments"]] == [101]
            assert second["note"] == issues.COMMENTS_NOTE.format(first=101, last=101)
            text, _answers = await read_comment(env, 101)
            assert text == long_comment
            whole = await execute(env, "github.get_issue", ISSUE)
            assert "note" not in whole  # page 1: a hundred short comments fit whole

    asyncio.run(main())


def test_a_comment_beyond_a_thousand_is_reached_by_its_page_of_one(store_dsn: str) -> None:
    """Comment 1500, cut on page 15 of 100: the note names page 1500 of one, which the formal checks admit (the depth
    rule, not the listings' 1000 pages), and that page reads the comment whole."""
    long_comment = "Review 1500: " + "r" * 99_987
    comments = review_comments(1499, 10)
    comments.append(
        {"id": 1500, "user": {"login": "reviewer"}, "body": long_comment, "created_at": "2026-12-18T18:00:00Z"}
    )

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", comments)) as env:
            params = {**ISSUE, "comments_page": 15}
            checks.BETWEEN["github.get_issue"](params)
            fifteenth = await execute(env, "github.get_issue", params)
            assert len(body_json(fifteenth)) <= pulls.RESULT_BUDGET
            assert fifteenth["note"] == issues.COMMENTS_NOTE.format(first=1500, last=1500)
            assert fifteenth["comments_next_page"] is None
            text, _answers = await read_comment(env, 1500)
            assert text == long_comment
            fourteenth = await execute(env, "github.get_issue", {**ISSUE, "comments_page": 14})
            assert (fourteenth["comments_next_page"], "note" in fourteenth) == (15, False)

    asyncio.run(main())


def test_comment_pages_are_bounded_by_their_depth() -> None:
    """`comments_page` times `comments_per_page` (default 100) at most 100000: 1000 pages of 100, every comment of an
    issue by its page of one; contract, runner and `next_page` share the bound."""
    between = checks.BETWEEN["github.get_issue"]
    base = {"repo": "o/app", "number": 1}
    for params in ({"comments_page": 1000}, {"comments_page": 100000, "comments_per_page": 1}, {}):
        between({**base, **params})
    for params in ({"comments_page": 1001}, {"comments_page": 2001, "comments_per_page": 50}):
        with pytest.raises(CheckFailed) as refused:
            between({**base, **params})
        assert refused.value.code == "params_invalid"
    rule = checks.TYPES["github.get_issue"].fields["comments_page"]
    assert [rule(value) for value in (1, 100000, 100001)] == [True, True, False]
    assert SCHEMAS.errors("ops/github.get_issue.params.json", {**base, "comments_page": 100001}) != []
    assert checks.MAX_COMMENT_DEPTH == pages.MAX_COMMENT_DEPTH == issues.WIDEST_PAGE
    link = httpx.Headers({"link": '<https://api.mock/x?page=1501>; rel="next"'})
    assert (pages.next_page(link), pages.next_page(link, 100000)) == (None, 1501)


def test_the_note_names_the_first_comment_cut_or_left_out() -> None:
    """By their places on GitHub's page: an entry that is no comment of the contract still counts."""
    kept = [{"body": "a"}, {"body": "b"}]
    note = issues.COMMENTS_NOTE.format
    assert issues.comment_note(kept, ["a", "b"], [0, 1], 2, page=3, per_page=2) is None
    assert issues.comment_note(kept, ["a", "b", "c"], [0, 1, 2], 3, page=3, per_page=3) == note(first=9, last=9)
    assert issues.comment_note(kept, ["a", "bb", "c"], [0, 1, 2], 3, page=2, per_page=3) == note(first=5, last=6)
    assert issues.comment_note([], ["a"], [0], 1, page=1, per_page=5) == note(first=1, last=1)
    # a malformed entry at place 1 and one at the end: the left-out "c" is comment 4 of the page, the page has 5
    assert issues.comment_note(kept, ["a", "b", "c"], [0, 2, 3], 5, page=1, per_page=10) == note(first=4, last=5)


def test_a_malformed_comment_does_not_shift_the_note(store_dsn: str) -> None:
    """A page of ten long comments whose second has no author (GitHub's answer for a deleted account): the answer
    leaves it out as no comment of the contract, and the note still names the first comment it cut or left out by its
    number on GitHub's page, up to the page's tenth, so pages of one reach every remaining comment."""
    comments: list[Any] = review_comments(10, 12_000)
    comments[1] = {**comments[1], "user": None}

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", comments)) as env:
            page = await execute(env, "github.get_issue", {**ISSUE, "comments_per_page": 10})
            assert len(body_json(page)) <= pulls.RESULT_BUDGET
            kept = [c["id"] for c in page["comments"]]
            assert kept[0] == 1
            assert 2 not in kept
            last = page["comments"][-1]
            cut = len(last["body"]) < len(f"Review {last['id']}: ") + 12_000
            first = last["id"] if cut else last["id"] + 1
            assert page["note"] == issues.COMMENTS_NOTE.format(first=first, last=10)
            for number in range(first, 11):  # each named comment, read by its page of one
                text, _answers = await read_comment(env, number)
                assert text == comments[number - 1]["body"]

    asyncio.run(main())


@pytest.mark.parametrize("keys", [pulls.PULL_KEYS, pulls.OLDER_PULL_KEYS])
def test_a_body_that_goes_on_keeps_a_character_in_every_order(keys: tuple[str, ...]) -> None:
    """A long body next to 3,000 files: in the current and in the former order the body keeps at least one character,
    so `body_next_offset` names a later character, and the result and its stored form keep the contract."""
    result: dict[str, Any] = {
        "number": 5,
        "title": "t",
        "body": "b" * 60_000,
        "state": "open",
        "draft": False,
        "mergeable": None,
        "mergeable_state": "unknown",
        "head": {"ref": "h", "sha": "a" * 40},
        "base": {"ref": "main", "sha": "b" * 40},
        "url": "https://github.com/o/r/pull/5",
        "files": [{"path": "x" * 200 + str(n), "status": "added", "additions": 1, "deletions": 0} for n in range(3000)],
        "comments": [],
        "truncated": False,
        "body_offset": 0,
        "body_next_offset": pulls.MAX_TEXT,
    }
    continued = "body" if keys == pulls.PULL_KEYS else None
    pulls.fit(result, keys, continued)
    pulls.follow(result, "b" * 60_000)
    assert len(body_json(result)) <= pulls.RESULT_BUDGET
    assert result["body"]
    assert result["body_next_offset"] == len(result["body"]) >= 1
    assert SCHEMAS.errors("ops/github.get_pull_request.result.json", result) == []
    assert SCHEMAS.errors("ops/objects.json#/$defs/stored_result_github_get_pull_request", result) == []


def test_a_page_of_one_past_the_last_comment(store_dsn: str) -> None:
    """A page of one comment beyond the last: no comment, `comment_offset` as asked, nothing to continue."""

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", review_comments(1, 10))) as env:
            params = {**ISSUE, "comments_per_page": 1, "comments_page": 5, "comment_offset": 7}
            checks.BETWEEN["github.get_issue"](params)
            past = await execute(env, "github.get_issue", params)
            assert (past["comments"], past["comment_offset"], past["comment_next_offset"]) == ([], 7, None)
            assert (past["truncated"], past["comments_next_page"], "note" in past) == (False, None, False)

    asyncio.run(main())


def test_comment_offset_is_checked_by_the_contract_and_the_runner() -> None:
    between = checks.BETWEEN["github.get_issue"]
    base = {"repo": "o/app", "number": 1}
    for params in ({"comment_offset": 5}, {"comments_per_page": 2, "comment_offset": 5}):
        with pytest.raises(CheckFailed) as refused:
            between({**base, **params})
        assert refused.value.code == "params_invalid"
    with pytest.raises(CheckFailed):
        between({**base, "comments_per_page": 1, "comment_offset": 5, "body_offset": 3})
    for params in ({"comments_per_page": 1, "comment_offset": 5}, {"comments_per_page": 1, "comment_offset": 0}, {}):
        between({**base, **params})
    rule = checks.TYPES["github.get_issue"].fields["comment_offset"]
    assert [rule(value) for value in (0, 262144, 262145, -1)] == [True, True, False, False]
    assert SCHEMAS.errors("ops/github.get_issue.params.json", {**base, "comment_offset": 262145}) != []


def test_a_long_comment_page_gives_way_after_the_body_and_says_how_to_read_on(store_dsn: str) -> None:
    """The body gives way first (it is continued), then the newest comments of the page - with a note to ask for a
    smaller page - so every comment stays within reach of some answer (here comments that fit an answer; a longer one
    goes on with `comment_offset`, `test_a_comment_longer_than_an_answer_is_read_whole_in_parts`)."""
    budget = Budget()
    comments = review_comments(8, 12_000)

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, LONG_TEXT, comments)) as env:
            first = await execute(env, "github.get_issue", ISSUE)
            assert len(body_json(first)) <= pulls.RESULT_BUDGET
            assert (first["body"], first["body_next_offset"]) == (LONG_TEXT[0], 1)
            kept = [c["id"] for c in first["comments"]]
            assert 0 < len(kept) < 8
            assert kept == list(range(1, len(kept) + 1))
            assert (first["truncated"], "note" in first) == (True, True)
            assert all(len(c["body"]) == len(f"Review {c['id']}: ") + 12_000 for c in first["comments"])
            # as the note says: a smaller page reaches every comment, each one whole
            seen: list[int] = []
            page: int | None = 1
            while page is not None:
                one = await execute(env, "github.get_issue", {**ISSUE, "comments_per_page": 2, "comments_page": page})
                assert len(body_json(one)) <= pulls.RESULT_BUDGET
                assert "note" not in one
                seen += [c["id"] for c in one["comments"]]
                page = one["comments_next_page"]
            assert seen == list(range(1, 9))

    asyncio.run(main())


def test_a_short_text_is_answered_as_before(store_dsn: str) -> None:
    budget = Budget()

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, "Short text.", review_comments(2, 10))) as env:
            issue = await execute(env, "github.get_issue", ISSUE)
            assert (issue["body"], issue["body_offset"], issue["body_next_offset"]) == ("Short text.", 0, None)
            assert (issue["truncated"], "note" in issue, len(issue["comments"])) == (False, False, 2)
            pull = await execute(env, "github.get_pull_request", FULL_PULL)
            assert (pull["body"], pull["body_next_offset"], pull["truncated"]) == ("Short text.", None, False)
            beyond = await execute(env, "github.get_issue", {**ISSUE, "body_offset": 100})
            assert (beyond["body"], beyond["body_next_offset"], beyond["comments"]) == ("", None, [])
            # body_offset alone asks for the full answer (no brief answer without a body)
            offset_only = await execute(
                env, "github.get_pull_request", {"repo": "o/app", "number": 2171, "body_offset": 6}
            )
            assert (offset_only["body"], offset_only["body_offset"], "brief" in offset_only) == ("text.", 6, False)

    asyncio.run(main())


def test_brief_with_body_offset_is_refused() -> None:
    between = checks.BETWEEN["github.get_pull_request"]
    with pytest.raises(CheckFailed) as refused:
        between({"repo": "o/app", "number": 1, "brief": True, "body_offset": 4})
    assert refused.value.code == "params_invalid"
    for params in ({"brief": False, "body_offset": 4}, {"body_offset": 4}, {"brief": True}, {}):
        between({"repo": "o/app", "number": 1, **params})


NEW_VM, OLD_VM = "vm-0000c001", "vm-0000c002"
"""A VM whose golden has `READABLE` and one whose golden has every other change of `older_forms` but not it."""


async def seed_guests(pool: Any) -> None:
    """The golden records of `NEW_VM` and `OLD_VM` and the VMs themselves in the test database, as the golden builder
    and the VM manager write them: the gates read them through `current_guest`'s own query."""
    gates = (feature for feature, _form in guest_features.older_forms())
    others = [
        gate.name for gate in gates if isinstance(gate, guest_features.Change) and gate != guest_features.READABLE
    ]
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, guest_changes, image_digest,"
            " state) VALUES ('readable-new', 'golden-readable-new', '2.1.330', '9.0.0', %s, 'sha256:x', 'ready'),"
            " ('readable-old', 'golden-readable-old', '2.1.330', '9.0.0', %s, 'sha256:x', 'retired')",
            ([*others, guest_features.READABLE.name], others),
        )
        for vm_id, golden in ((NEW_VM, "readable-new"), (OLD_VM, "readable-old")):
            await conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES (%s, %s, %s, 'running', 'h', 2, 4096)",
                (vm_id, f"lima-{vm_id}", golden),
            )


def on_vm(env: Env, params: dict[str, Any], vm_id: str | None) -> OperationContext:
    """The context of an operation of a session on `vm_id` whose store is the test database (`env.pool`)."""
    ctx = context_for(env, params)
    operation = SimpleNamespace(**vars(ctx.operation), vm_id=vm_id)
    return replace(ctx, env=SimpleNamespace(db=env.pool), operation=operation)  # type: ignore[arg-type]


def test_an_older_guest_gets_a_valid_answer_without_the_new_fields(store_dsn: str) -> None:
    """A guest before `READABLE` cannot continue a body and refuses fields its contracts do not know. The executors
    cut its answer in the former order - the comments give way before the body, so it keeps the most of its body that
    fits the answer (the former 200 KiB answer was the one a session could not read) - and `answer_for` (the path of
    every operation answer and of `get_operation`) leaves the new fields out and marks a body that goes on
    `truncated`; a guest with the change gets the answer as it is. The guests are golden records of the test
    database, read by the gates' own query."""
    budget = Budget()

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, LONG_TEXT, review_comments(8, 12_000))) as env:
            await seed_guests(env.pool)
            for op_type, params in (("github.get_issue", ISSUE), ("github.get_pull_request", FULL_PULL)):
                ctx = on_vm(env, params, NEW_VM)
                assert await pulls.readable(ctx) is True
                newer = await EXECUTORS[op_type](ctx)
                assert len(newer["body"]) == 1  # a current guest: the body gave way first and is continued
                ctx = on_vm(env, params, OLD_VM)
                assert await pulls.readable(ctx) is False
                result = await EXECUTORS[op_type](ctx)
                assert len(body_json(result)) <= pulls.RESULT_BUDGET
                assert len(result["body"]) > 30_000  # the former order: the comments gave way first
                assert "comment_offset" not in result
                answer = {"operation_id": "o", "status": "succeeded", "result": result}
                assert await guest_features.answer_for(env.pool, NEW_VM, answer, op_type) == answer
                older = (await guest_features.answer_for(env.pool, OLD_VM, answer, op_type))["result"]
                assert not guest_features.BODY_FIELDS & set(older)
                assert older["truncated"] is True
                assert older["body"] == result["body"]
                assert SCHEMAS.errors(f"ops/{op_type}.result.json", older) == []
            # no VM yet: a new one gets the current golden
            assert await pulls.readable(on_vm(env, ISSUE, None)) is True
            short = {"operation_id": "o", "status": "succeeded", "result": {"body_offset": 0, "body_next_offset": None}}
            assert guest_features.without_body_window(short)["result"] == {"truncated": False}
            listing = {"status": "succeeded", "result": {"issues": [], "note": "kept", "truncated": True}}
            assert guest_features.without_body_window(listing) == listing
            assert (guest_features.READABLE, guest_features.without_body_window) in guest_features.older_forms()

    asyncio.run(main())


def test_an_older_guest_sees_a_later_part_as_truncated(store_dsn: str) -> None:
    """The last part of a body or of a comment, read for a newer guest and seen by an older one (`get_operation` of
    another session of the task): nothing goes on, but the part starts later, so the former answer is `truncated` -
    never a whole pull request without files or comments."""

    async def main() -> None:
        long_comment = "Review 1: " + "r" * 60_000
        comments = [
            {"id": 1, "user": {"login": "reviewer"}, "body": long_comment, "created_at": "2026-12-18T18:00:00Z"}
        ]
        async with mocked(store_dsn, github_double(Budget(), LONG_TEXT, comments)) as env:
            await seed_guests(env.pool)
            _text, parts = await read_all(env, "github.get_pull_request", FULL_PULL)
            last = parts[-1]
            assert (last["body_offset"] > 0, last["body_next_offset"], last["files"]) == (True, None, [])
            _comment, pieces = await read_comment(env, 1)
            tail = pieces[-1]
            assert (tail["comment_offset"] > 0, tail["comment_next_offset"]) == (True, None)
            for op_type, result in (("github.get_pull_request", last), ("github.get_issue", tail)):
                stored = {"operation_id": "o", "status": "succeeded", "result": result}
                seen = (await guest_features.answer_for(env.pool, OLD_VM, stored, op_type))["result"]
                assert (seen["truncated"], guest_features.BODY_FIELDS & set(seen)) == (True, frozenset())
                assert SCHEMAS.errors(f"ops/{op_type}.result.json", seen) == []
            # a part from the start that reaches the end is the whole text: not truncated for an older guest either
            whole = {"operation_id": "o", "status": "succeeded", "result": {"body_offset": 0, "body_next_offset": None}}
            assert guest_features.without_body_window(whole)["result"] == {"truncated": False}

    asyncio.run(main())


def test_an_older_guest_never_gets_a_comment_page_above_its_contract(store_dsn: str) -> None:
    """Page 1000 of one with comment 1001 after it: a guest with `READABLE` is named page 1001 (the depth rule), a
    guest without it gets null as before, since its contract bounds `comments_next_page` to 1000 and it would refuse
    the answer."""

    async def main() -> None:
        async with mocked(store_dsn, github_double(Budget(), "Short text.", review_comments(1001, 10))) as env:
            await seed_guests(env.pool)
            params = {**ISSUE, "comments_per_page": 1, "comments_page": 1000}
            newer = await EXECUTORS["github.get_issue"](on_vm(env, params, NEW_VM))
            assert ([c["id"] for c in newer["comments"]], newer["comments_next_page"]) == ([1000], 1001)
            result = await EXECUTORS["github.get_issue"](on_vm(env, params, OLD_VM))
            answer = {"operation_id": "o", "status": "succeeded", "result": result}
            older = (await guest_features.answer_for(env.pool, OLD_VM, answer, "github.get_issue"))["result"]
            assert ([c["id"] for c in older["comments"]], older["comments_next_page"]) == ([1000], None)
            assert SCHEMAS.errors("ops/github.get_issue.result.json", older) == []
            # `get_operation` of an older guest reads an answer a newer guest's operation stored: it gets null as well
            stored = {"operation_id": "o", "status": "succeeded", "result": newer}
            seen = (await guest_features.answer_for(env.pool, OLD_VM, stored, "github.get_issue"))["result"]
            assert (seen["comments_next_page"], seen["truncated"]) == (None, True)
            assert not guest_features.BODY_FIELDS & set(seen)
            assert (await guest_features.answer_for(env.pool, NEW_VM, stored, "github.get_issue")) == stored

    asyncio.run(main())


@pytest.mark.parametrize("op_type", ["github.get_issue", "github.get_pull_request"])
def test_body_offset_is_checked_by_the_contract_and_the_runner(op_type: str) -> None:
    rule = checks.TYPES[op_type].fields["body_offset"]
    for value, valid in ((0, True), (4096, True), (262144, True), (262145, False), (-1, False), (True, False)):
        assert rule(value) is valid
        params = {"repo": "o/app", "number": 1, "body_offset": value}
        assert (SCHEMAS.errors(f"ops/{op_type}.params.json", params) == []) is valid
