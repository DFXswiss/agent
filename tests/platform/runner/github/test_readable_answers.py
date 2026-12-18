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
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from agent_runner.crypto.encoding import body_json
from agent_runner.github import pulls
from agent_runner.github.client import GitHubOptions
from agent_runner.operations import checks
from agent_runner.subagents import guest_features

from ..credentials.kit import ALICE, Env, github_body, kit_env, make_record
from .test_executors import SCHEMAS, execute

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
            # a continuation reads the pull request once: no files, comments, patches or second read for mergeable
            assert all(answer["files"] == [] and answer["comments"] == [] for answer in answers[1:])
            first = ["GET /repos/o/app/pulls/2171"] * 3 + ["GET /repos/o/app/pulls/2171/files"]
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


def test_a_comment_longer_than_an_answer_is_cut_never_left_out(store_dsn: str) -> None:
    """GitHub allows 65,536 characters per comment, more than one answer holds: the last comment of a page is cut
    (`truncated`) instead of left out, so a page of one comment shows it and no note sends the session in a circle."""
    budget = Budget()
    comments = review_comments(2, 65_000)

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, "Short text.", comments)) as env:
            for page in (1, 2):
                one = await execute(env, "github.get_issue", {**ISSUE, "comments_per_page": 1, "comments_page": page})
                assert len(body_json(one)) <= pulls.RESULT_BUDGET
                assert [c["id"] for c in one["comments"]] == [page]
                assert one["comments"][0]["body"].startswith(f"Review {page}: rrr")
                assert (one["truncated"], "note" in one) == (True, False)
                # the body gave way first and goes on where the answer ends
                assert one["body"]
                assert "Short text.".startswith(one["body"])
                assert one["body_next_offset"] in (None, len(one["body"]))
            both = await execute(env, "github.get_issue", ISSUE)
            assert ([c["id"] for c in both["comments"]], "note" in both) == ([1], True)
            pull = await execute(env, "github.get_pull_request", FULL_PULL)
            assert [c["id"] for c in pull["comments"]] == [1]
            assert len(body_json(pull)) <= pulls.RESULT_BUDGET

    asyncio.run(main())


def test_a_long_comment_page_gives_way_after_the_body_and_says_how_to_read_on(store_dsn: str) -> None:
    """The body gives way first (it is continued), then the newest comments of the page - with a note to ask for a
    smaller page - so every comment stays within reach of some answer (here comments that fit an answer; a longer one
    is cut, `test_a_comment_longer_than_an_answer_is_cut_never_left_out`)."""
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
    with pytest.raises(checks.CheckFailed) as refused:
        between({"repo": "o/app", "number": 1, "brief": True, "body_offset": 4})
    assert refused.value.code == "params_invalid"
    for params in ({"brief": False, "body_offset": 4}, {"body_offset": 4}, {"brief": True}, {}):
        between({"repo": "o/app", "number": 1, **params})


def test_an_older_guest_gets_a_valid_answer_without_the_new_fields(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest before `READABLE` refuses fields its contracts do not know: `answer_for` - the path of every operation
    answer and of `get_operation` - gives such a guest the answer without them, and a body that goes on is `truncated`
    for it, since it cannot ask for the rest; a guest with the change gets the answer as it is."""
    budget = Budget()

    async def current_guest(_db: Any, vm_id: str | None, feature: Any = None) -> bool:
        return not (vm_id == "vm-old" and feature is guest_features.READABLE)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)

    async def main() -> None:
        async with mocked(store_dsn, github_double(budget, LONG_TEXT, review_comments(8, 12_000))) as env:
            for op_type, params in (("github.get_issue", ISSUE), ("github.get_pull_request", FULL_PULL)):
                result = await execute(env, op_type, params)
                answer = {"operation_id": "o", "status": "succeeded", "result": result}
                assert await guest_features.answer_for(None, "vm-new", answer, op_type) == answer
                older = (await guest_features.answer_for(None, "vm-old", answer, op_type))["result"]
                assert not {"body_offset", "body_next_offset", "note"} & set(older)
                assert older["truncated"] is True
                assert older["body"] == result["body"]
                assert SCHEMAS.errors(f"ops/{op_type}.result.json", older) == []
            short = {"operation_id": "o", "status": "succeeded", "result": {"body_offset": 0, "body_next_offset": None}}
            assert guest_features.without_body_window(short)["result"] == {"truncated": False}
            listing = {"status": "succeeded", "result": {"issues": [], "note": "kept", "truncated": True}}
            assert guest_features.without_body_window(listing) == listing
            assert (guest_features.READABLE, guest_features.without_body_window) in guest_features.older_forms()

    asyncio.run(main())


@pytest.mark.parametrize("op_type", ["github.get_issue", "github.get_pull_request"])
def test_body_offset_is_checked_by_the_contract_and_the_runner(op_type: str) -> None:
    rule = checks.TYPES[op_type].fields["body_offset"]
    for value, valid in ((0, True), (4096, True), (262144, True), (262145, False), (-1, False), (True, False)):
        assert rule(value) is valid
        params = {"repo": "o/app", "number": 1, "body_offset": value}
        assert (SCHEMAS.errors(f"ops/{op_type}.params.json", params) == []) is valid
