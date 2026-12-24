"""U-RUN-github (ADR-1145): one review comment of a kind per head, and the label `ci` without a second comment.

The owner's finding on DFXswiss/agent#1105: the same Review 1 of head 8379f042 was posted twice, 30 seconds apart,
because the label `ci` came after the comment and the documents named a second comment as the way out. Here: the facts
of the review comments the runner reads for the hub, which decides (the runner refuses nothing itself); the facts in
the registration (only towards a hub that takes them) and of `web.request`; the message of the hub's refusal, which
names the existing comment, through the pipeline; the answer for an older guest; the label `ci` the executor of
`github.comment` sets before the platform's defect-free Review 1 on a draft; and the gate `github.update_pull_request`
dispatches when it adds `ci`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, unquote

import httpx
import psycopg
import pytest

from agent_cli.a38_review import CommentCheck
from agent_runner.credentials import identities
from agent_runner.crypto import context as crypto_context
from agent_runner.github import (
    a38,
    app,
    approval_gate,
    comments,
    identity,
    label_ci,
    labeller,
    ops,
    precheck,
    pull_update,
    review_once,
    text_gate,
)
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import register
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.subagents import guest_features

from ..operations.kit import OKit
from .conftest import REPO
from .conftest import GitHub as Double
from .test_executors import precheck_request
from .test_issues import mocked_env
from .test_pipeline import pipeline_run

ROOT = Path(__file__).resolve().parents[4]
HEAD = "8379f042" + "0" * 32
OLDER = "b" * 40
AUTHOR = 101
"""The pull request's author: the only poster whose review comments the guard counts."""
FIRST = 7697300374
SECOND_LANES = [{"id": "conformity-b"}, {"id": "logic-b"}]


def review_body(head: str = HEAD, defects: object = 0, *, second: bool = False, extra: str = "") -> str:
    """A review comment as the platform posts it (its kind from its lanes, `defects` and `head` in its block)."""
    lanes = SECOND_LANES if second else [{"id": "conformity-a"}, {"id": "logic-a"}]
    data = {"schema": "a38-review/v1", "head": head, "passes": 2, "defects": defects, "lanes": lanes}
    title = "Second review with Review session x" if second else "First review with Review session x"
    block = json.dumps(data, separators=(",", ":"))
    return f"EN:\n{title}\nReady.{extra}\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"


def comment(body: str, comment_id: int = FIRST, user: int = AUTHOR) -> dict[str, Any]:
    return {"id": comment_id, "body": body, "user": {"id": user, "login": "octo-user", "type": "User"}}


class Client:
    """The two reads of `read_facts`: the pull request and its comments (None: the read fails)."""

    def __init__(self, pull: object = None, comments: list[Any] | None = None, *, pull_fails: bool = False) -> None:
        self.pull = {"head": {"sha": HEAD}, "user": {"id": AUTHOR}} if pull is None else pull
        self.comments = comments
        self.pull_fails = pull_fails
        self.seen: list[str] = []

    async def request(self, method: str, path: str, **_kw: Any) -> Any:
        self.seen.append(f"{method} {path}")
        if self.pull_fails:
            raise GitHubError("server_error", status=502)
        return SimpleNamespace(data=self.pull)

    async def items(self, path: str, max_pages: int) -> list[Any]:
        self.seen.append(f"GET {path} pages={max_pages}")
        if self.comments is None:
            raise GitHubError("server_error", status=502)
        return self.comments


def read(client: Client, body: str, *, a38_review: bool = True) -> dict[str, Any]:
    found = asyncio.run(review_once.read_facts(client, REPO, 1105, body, a38_review=a38_review))  # type: ignore[arg-type]
    return found.registration()


def facts(**changes: Any) -> dict[str, Any]:
    """The facts of the pre-check data (with `model`)."""
    found = {"review": True, "run": "first", "head": HEAD, "defects": 0, "blocks_merge": None, "model": None}
    return {**found, "posted": [], **changes}


def held(
    comment_id: int, defects: int | None = 0, blocks_merge: bool | None = None, model: str | None = None
) -> dict[str, Any]:
    """A posted review of `posted`."""
    return {"comment_id": comment_id, "defects": defects, "blocks_merge": blocks_merge, "model": model}


def without_models(found: dict[str, Any]) -> dict[str, Any]:
    """The facts as a hub below `limits.api` 7 gets them: no `model`, in the review or in a posted review."""
    posted = found.get("posted")
    kept = {name: value for name, value in found.items() if name != "model"}
    if isinstance(posted, list):
        kept["posted"] = [{name: value for name, value in item.items() if name != "model"} for item in posted]
    return kept


# --- the facts ------------------------------------------------------------------------------------------------------


def test_the_incident_of_1105_is_named_for_the_hub() -> None:
    """The first Review 1 of 8379f042 is on the pull request; the second one, with the extra line, names it - and the
    hub refuses on it (`hub/operations/test_reviews.py`)."""
    again = review_body(extra="\nPosted again after the label `ci` was set, so the gate starts the light checks.")
    client = Client(comments=[comment(review_body())])
    assert read(client, again) == facts(posted=[held(FIRST)])
    assert client.seen == [f"GET /repos/{REPO}/pulls/1105", f"GET /repos/{REPO}/issues/1105/comments pages=10"]


def test_only_reviews_of_the_same_kind_head_and_author_are_named() -> None:
    comments_held = [
        comment(review_body(OLDER), 1),  # a former head
        comment(review_body(second=True), 2),  # another kind
        comment(review_body(), 3, user=7),  # not the pull request's author: the guard does not count it
        comment("Looks good.", 4),  # no review
        comment(review_body(defects=2), 5),  # the same kind and head with another result
        comment(review_body(defects="x"), 6),  # the same kind and head, result unknown
        {"id": 8, "body": review_body(), "user": None},  # no poster
        comment(review_body(), 0),  # no comment ID
        "not a comment",
    ]
    found = read(Client(comments=comments_held), review_body())
    assert found == facts(posted=[held(5, 2), held(6, None)])
    second = read(Client(comments=comments_held), review_body(defects=1, second=True))
    assert second == facts(run="second", defects=1, posted=[held(2)])


def test_a_review_of_an_ancestor_head_is_held_and_claimed_under_the_head_it_names() -> None:
    """Review 2 of #1145 at 8f7d3f54: the Review 1 of X is on the pull request, its current head is Y, a markdown-only
    commit after X (the guard still counts a Review 1 of X). The same Review 1 of X posted again names the one of X,
    so the hub refuses it, and the claim is keyed on X, not on Y."""
    current = "c" * 40
    client = Client(pull={"head": {"sha": current}, "user": {"id": AUTHOR}}, comments=[comment(review_body(HEAD))])
    assert read(client, review_body(HEAD)) == facts(head=HEAD, posted=[held(FIRST)])
    assert read(client, review_body(current)) == facts(head=current, posted=[])
    unnamed = review_body().replace(f'"head":"{HEAD}"', '"head":"8379f042"')  # no full commit ID: the current head
    assert read(client, unnamed)["head"] == current


def test_a_comment_that_is_no_review_reads_nothing() -> None:
    client = Client(comments=[])
    assert read(client, "Thanks, merged.", a38_review=False) == review_once.NOT_A_REVIEW.registration()
    assert client.seen == []
    assert review_once.NOT_A_REVIEW.registration() == {
        "review": False,
        "run": None,
        "head": None,
        "defects": None,
        "blocks_merge": None,
        "model": None,
        "posted": None,
    }


def v2_second(defects: int, blocks_merge: object, head: str = HEAD) -> str:
    """A Review 2 comment of schema v2 whose block names `blocks_merge`."""
    body = review_body(head, defects, second=True)
    return body.replace('"a38-review/v1"', '"a38-review/v2"').replace(
        f'"defects":{defects}', f'"defects":{defects},"blocks_merge":{json.dumps(blocks_merge)}'
    )


def test_a_review_2_names_its_blocks_merge_and_a_review_1_none() -> None:
    """Review 2 of #1145 at d8af2d57: a Review 2 with `blocks_merge` false after a blocking one of the same head and
    with the same `defects` clears it (`docs/a38.md`, "Review completion"); its result includes `blocks_merge`, so the
    hub tells it from a repetition. A Review 1 names none, also when its block carries one."""
    blocking = comment(v2_second(2, True), 11)
    plain = comment(review_body(defects=2, second=True), 12)  # schema v1: no blocks_merge
    odd = comment(v2_second(2, "yes"), 13)  # not a boolean: none
    clearing = read(Client(comments=[blocking, plain, odd]), v2_second(2, False))
    assert clearing == facts(
        run="second", defects=2, blocks_merge=False, posted=[held(11, 2, True), held(12, 2), held(13, 2)]
    )
    assert read(Client(comments=[]), v2_second(2, True))["blocks_merge"] is True
    assert read(Client(comments=None), v2_second(2, True)) == facts(
        run="second", defects=2, blocks_merge=True, posted=None
    )
    assert read(Client(pull_fails=True), v2_second(2, True)) == facts(
        run="second", head=None, defects=2, blocks_merge=True, posted=None
    )
    first = review_body().replace('"defects":0', '"defects":0,"blocks_merge":false')
    flagged = comment(first, 14)
    assert read(Client(comments=[flagged]), first) == facts(posted=[held(14)])
    assert review_once.flag({"blocks_merge": True}, "first") is None
    assert review_once.flag({"blocks_merge": True}, "second") is True
    assert review_once.flag({"blocks_merge": 1}, "second") is None


def v2_counted(defects: int, merge_blockers: object, head: str = HEAD) -> str:
    """A Review 2 comment of schema v2 whose block carries `merge_blockers` in place of `blocks_merge` (the switch
    `finding_classes`, ADR-2294)."""
    body = review_body(head, defects, second=True)
    return body.replace('"a38-review/v1"', '"a38-review/v2"').replace(
        f'"defects":{defects}', f'"defects":{defects},"merge_blockers":{json.dumps(merge_blockers)}'
    )


def counted(**changes: Any) -> dict[str, Any]:
    """The facts of a Review 2 whose block carries `merge_blockers`: the count in place of `blocks_merge`."""
    found = {"review": True, "run": "second", "head": HEAD, "defects": 0, "merge_blockers": 0, "model": None}
    return {**found, "posted": [], **changes}


def held_counted(comment_id: int, defects: int | None = 0, merge_blockers: int | None = 0) -> dict[str, Any]:
    """A posted Review 2 whose block carries `merge_blockers`."""
    return {"comment_id": comment_id, "defects": defects, "merge_blockers": merge_blockers, "model": None}


def test_a_review_2_with_the_count_names_merge_blockers_in_place_of_blocks_merge() -> None:
    """Review 2 of #2294 (D1): a Review 2 block that carries `merge_blockers` is registered with the count in place of
    `blocks_merge`, the review and each posted review alike; a block without it registers exactly as before, so the
    hub's switch decides which shape it takes (`agent_hub.operations.reviews.shaped`)."""
    blocking = comment(v2_counted(2, 2), 21)
    flagged = comment(v2_second(2, True), 22)  # an older comment of the same head: still blocks_merge
    odd = comment(v2_counted(2, "two"), 23)  # no integer: the count is unknown
    found = read(Client(comments=[blocking, flagged, odd]), v2_counted(0, 0))
    assert found == counted(posted=[held_counted(21, 2, 2), held(22, 2, True), held_counted(23, 2, None)])
    assert "blocks_merge" not in found
    assert read(Client(comments=[]), v2_counted(1, 1))["merge_blockers"] == 1
    unread = read(Client(pull_fails=True), v2_counted(1, 1))
    assert unread == counted(head=None, defects=1, merge_blockers=1, posted=None)
    first = review_body().replace('"defects":0', '"defects":0,"merge_blockers":0')  # Review 1 names no count
    assert read(Client(comments=[]), first) == facts()
    assert (review_once.counted({"merge_blockers": 0}, "second"), review_once.counted({}, "second")) == (True, False)
    assert review_once.counted({"merge_blockers": 0}, "first") is False
    assert [review_once.blockers({"merge_blockers": v}, "second") for v in (0, 3, -1, True, None)] == [
        0,
        3,
        None,
        None,
        None,
    ]


def test_the_registration_keeps_merge_blockers_in_place_of_blocks_merge() -> None:
    """`registration` carries `merge_blockers` where the facts name it, towards every hub, and `blocks_merge`
    otherwise, exactly as before (ADR-2294)."""
    found = counted(defects=1, merge_blockers=1, posted=[held_counted(21, 2, 2), held(22, 2, True)])
    sent = review_once.registration(found, models=True)
    assert sent == found
    assert list(sent) == ["review", "run", "head", "defects", "merge_blockers", "posted", "model"]
    assert sent["posted"] == [held_counted(21, 2, 2), held(22, 2, True)]
    older = review_once.registration(found)
    assert "model" not in older
    assert older["merge_blockers"] == 1
    assert older["posted"] == [without_models(held_counted(21, 2, 2)), without_models(held(22, 2, True))]
    plain = review_once.registration(facts(run="second", defects=1, blocks_merge=True), models=True)
    assert list(plain) == ["review", "run", "head", "defects", "blocks_merge", "posted", "model"]


def test_the_message_of_a_review_2_with_the_count_reads_it_as_the_hub_does() -> None:
    """Review 2 of #2294 at 66749ee9 (D1): the refusal names a posted comment only when the hub compares it
    (`agent_hub.operations.reviews.readable`): a Review 2 with the count is the same result as a posted one with the
    count and the same `defects`; a posted comment of the other shape - a boolean `blocks_merge` next to a new count,
    a count next to a new `blocks_merge` - is never named, so the review that replaces it on the same head is none."""
    known = counted(defects=2, merge_blockers=2, posted=[held_counted(21, 2, 2)])
    text = review_once.message(known, REPO, 1105)
    assert "#issuecomment-21" in text
    assert "merge_blockers 2" in text
    switched_on = counted(defects=2, merge_blockers=2, posted=[held(22, 2, True)])
    assert "#issuecomment-22" not in review_once.message(switched_on, REPO, 1105)
    switched_off = facts(run="second", defects=2, blocks_merge=True, posted=[held_counted(21, 2, 2)])
    assert "#issuecomment-21" not in review_once.message(switched_off, REPO, 1105)
    plain = counted(defects=2, merge_blockers=2, posted=[held(23, 2)])  # schema v1: read in both states
    assert "#issuecomment-23" in review_once.message(plain, REPO, 1105)
    unread = counted(defects=2, merge_blockers=2, posted=[held_counted(24, 2, None)])
    assert "#issuecomment-24" in review_once.message(unread, REPO, 1105)


def test_a_fact_that_cannot_be_read_stays_unknown() -> None:
    """The runner refuses nothing (KONZEPT E-76): what does not read is `None`, and the hub refuses on it."""
    body = review_body()
    assert read(Client(pull_fails=True), body) == facts(head=None, posted=None)
    assert read(Client(comments=None), body) == facts(posted=None)
    assert read(Client(pull={"head": {"sha": "8379f042"}, "user": {"id": AUTHOR}}), body) == facts(
        head=None, posted=None
    )
    assert read(Client(pull={"head": {"sha": HEAD}}), body) == facts(head=None, posted=None)
    assert read(Client(pull=["not", "an", "object"]), body) == facts(head=None, posted=None)
    unreadable = body.replace('"defects":0', '"defects":0,"defects":1')  # a duplicate key: the guard reads no block
    assert read(Client(comments=[]), unreadable) == facts(run=None, defects=None, posted=None)
    assert read(Client(comments=[]), review_body(defects=-1)) == facts(defects=None)


def test_the_kind_and_the_count_of_a_block() -> None:
    assert review_once.run_of({"lanes": SECOND_LANES}) == "second"
    assert review_once.run_of({"lanes": [*SECOND_LANES, {"id": "x"}]}) == "first"
    assert review_once.run_of({"lanes": "none"}) == "first"
    assert [review_once.count(value) for value in (0, 3, -1, True, "0", None)] == [0, 3, None, None, None, None]
    assert review_once.block(None) is None
    assert review_once.block("[" * 20_000) is None


def with_double(dsn: str, handle: Any, body: Any) -> None:
    async def main() -> None:
        async with mocked_env(dsn, handle) as env:
            await body(env)

    asyncio.run(main())


def test_the_pre_check_names_the_facts_and_refuses_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`github.comment`: the comment gate, then the facts into the pre-check data with the resolved identity."""
    seen: list[str] = []
    answers: dict[str, Any] = {
        "/user": {"id": AUTHOR, "login": "octo-user"},
        f"/repos/{REPO}": {"full_name": REPO, "permissions": {"push": True}},
        f"/repos/{REPO}/pulls/1105": {"head": {"sha": HEAD}, "user": {"id": AUTHOR}},
        f"/repos/{REPO}/issues/1105/comments": [comment(review_body())],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        found = answers.get(request.url.path)
        return httpx.Response(200, json=found) if found is not None else httpx.Response(404, json={})

    async def gate(_request: Any) -> Any:  # the comment gate and its model check have suites of their own
        return SimpleNamespace(dedupe={}, data={"kept": True})

    monkeypatch.setattr(text_gate, "checked", gate)

    async def body(env: Any) -> None:
        params = {"repo": REPO, "number": 1105, "body": review_body(), "a38_review": True}
        found = await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert found.data["kept"] is True
        assert found.data[review_once.DATA] == facts(posted=[held(FIRST)])
        assert not any(line.startswith("POST") for line in seen)
        answers.pop(f"/repos/{REPO}/pulls/1105")  # the pull request does not read: unknown, never a refusal
        found = await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert found.data[review_once.DATA] == facts(head=None, posted=None)

    with_double(store_dsn, handle, body)


def test_an_identity_that_cannot_open_leaves_the_facts_unknown(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def gate(_request: Any) -> Any:
        return SimpleNamespace(dedupe={}, data={})

    async def closed(*_args: Any, **_kw: Any) -> Any:
        raise GitHubError("server_error", status=502)

    monkeypatch.setattr(text_gate, "checked", gate)
    monkeypatch.setattr(review_once, "read_facts", closed)

    async def body(env: Any) -> None:
        params = {"repo": REPO, "number": 1105, "body": review_body()}
        found = await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert found.data[review_once.DATA] == {
            "review": True,
            "run": None,
            "head": None,
            "defects": None,
            "blocks_merge": None,
            "model": None,
            "posted": None,
        }

    def handle(request: httpx.Request) -> httpx.Response:
        answers = {"/user": {"id": AUTHOR, "login": "octo-user"}, f"/repos/{REPO}": {"full_name": REPO}}
        found = answers.get(request.url.path)
        return httpx.Response(200, json=found) if found is not None else httpx.Response(404, json={})

    with_double(store_dsn, handle, body)


MALFORMED = [
    (review_body().replace('"defects":0', '"defects":0,"defects":1'), "JSON contains duplicate key: defects"),
    (review_body().replace("}\n```", "\n```"), "JSON is invalid: "),
    (review_body() + "\n<!-- /A38-REVIEW:v1 -->", "review markers missing or duplicated"),
    (review_body(defects="x"), review_once.DEFECTS_REASON),
    (review_body(defects=-1), review_once.DEFECTS_REASON),
    (review_body(defects=None), review_once.DEFECTS_REASON),
]


@pytest.mark.parametrize(("body", "reason"), MALFORMED, ids=[str(index) for index in range(len(MALFORMED))])
def test_a_review_the_guard_does_not_parse_is_refused_locally_with_the_guard_s_reason(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, body: str, reason: str
) -> None:
    """Review 1 of #1145: a malformed review is a local rejection (`params_invalid` with the guard's reason) in the
    pre-check, never the hub's `review_duplicate`; nothing is read at GitHub for it."""
    seen: list[str] = []

    async def gate(_request: Any) -> Any:
        return SimpleNamespace(dedupe={}, data={})

    monkeypatch.setattr(text_gate, "checked", gate)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        answers = {"/user": {"id": AUTHOR, "login": "octo-user"}, f"/repos/{REPO}": {"full_name": REPO}}
        found = answers.get(request.url.path)
        return httpx.Response(200, json=found) if found is not None else httpx.Response(404, json={})

    async def run(env: Any) -> None:
        params = {"repo": REPO, "number": 1105, "body": body, "a38_review": True}
        with pytest.raises(CheckFailed) as failed:
            await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert failed.value.code == "params_invalid"
        assert failed.value.pointers == ["/params/body"]
        assert str(failed.value.message).startswith(review_once.REFUSED + reason)
        assert not any("/pulls/" in path or "/comments" in path for path in seen)

    with_double(store_dsn, handle, run)


def test_broken_json_of_a_record_that_names_its_model_is_refused_with_the_json_error(store_dsn: str) -> None:
    """Test (a) of 2026-12-23, gap 4: a review comment with broken JSON was refused under the vendor-name rule, because
    the comment gate ran first and a block that does not parse lets no verified model name through. The guard's reason
    comes first now, with the real comment gate, and nothing is read at GitHub or at the hub for it."""
    named = {**SECOND_LANES[0], "result": "pass", "provider": "Anthropic", "model": "Claude Opus 5.5"}
    named["model_number"] = "claude-opus-5-5"
    data = {"schema": "a38-review/v1", "head": HEAD, "passes": 2, "defects": 0, "lanes": [named]}
    block = json.dumps(data, separators=(",", ":"))
    whole = (
        "EN:\nSecond review with Claude Opus 5.5\nReady.\n\n<!-- A38-REVIEW:v1 -->\n```json\n"
        f"{block}\n```\n<!-- /A38-REVIEW:v1 -->"
    )
    body = whole.replace("}\n```", "\n```")  # the closing brace is missing: the JSON does not parse
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        answers = {"/user": {"id": AUTHOR, "login": "octo-user"}, f"/repos/{REPO}": {"full_name": REPO}}
        found = answers.get(request.url.path)
        return httpx.Response(200, json=found) if found is not None else httpx.Response(404, json={})

    async def run(env: Any) -> None:
        params = {"repo": REPO, "number": 1105, "body": body, "a38_review": True}
        with pytest.raises(CheckFailed) as failed:
            await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert failed.value.code == "params_invalid", failed.value.message
        message = str(failed.value.message)
        assert message.startswith(review_once.REFUSED + "JSON is invalid"), message
        assert "vendor_names" not in message
        assert not any("/pulls/" in path or "/comments" in path for path in seen)

    with_double(store_dsn, handle, run)


def test_the_guard_s_reasons_of_a_block() -> None:
    assert review_once.unreadable(review_body()) is None
    assert review_once.unreadable(review_body(defects=3)) is None
    assert review_once.unreadable("no block") == "review markers missing or duplicated"
    deep = review_body().replace('"lanes":', '"x":' + "[" * 20_000 + "]" * 20_000 + ',"lanes":')
    assert str(review_once.unreadable(deep)).startswith("JSON is invalid")


# --- the registration -------------------------------------------------------------------------------------------------


def escaped_marker(text: str) -> str:
    """`text` with every character of the review marker written as a JSON `\\u` escape."""
    marker = "A38-REVIEW:v1"
    return text.replace(marker, "".join(f"\\u{ord(char):04x}" for char in marker))


GRAPHQL = 'mutation C($b: String!) { addComment(input: {subjectId: "I", body: $b}) { clientMutationId } }'
INLINE = 'mutation { addComment(input: {subjectId: "I", body: "MARKER"}) { clientMutationId } }'
"""An inline mutation whose body string is `MARKER` (replaced by the marker in GraphQL escapes)."""
UPDATE = 'MUTATION { updateIssueComment(input: {id: "C", body: "x"}) { clientMutationId } }'
ON_GRAPHQL = {"method": "POST", "url": "https://api.github.com/graphql"}
LINEAR = 'mutation { commentCreate(input: {issueId: "I", body: "Looks good"}) { success } }'
"""Linear's comment mutation: a comment of another service, never one the A38 guard reads."""


def quoted(text: str, rounds: int) -> str:
    for _round in range(rounds):
        text = quote(text, safe="")
    return text


WEB_REVIEWS: list[dict[str, Any]] = [
    {"url": "https://api.github.com/repos/o/r/issues/1/comments", "body": review_body()},
    {"body": json.dumps({"body": review_body()}).replace("<", "\\u003c")},
    {"body": escaped_marker(json.dumps({"body": review_body()}))},  # the marker itself in `\u` escapes
    {"body": "body=" + quote(review_body(), safe="")},  # a form body, percent-encoded
    {"body": "body=" + quote(quote(review_body(), safe=""), safe="")},  # percent-encoded twice
    {"body": quote(json.dumps({"body": review_body()}), safe="")},  # a percent-encoded JSON text
    {"body": json.dumps({"query": GRAPHQL, "variables": escaped_marker(json.dumps({"b": review_body()}))})},
    {"body": json.dumps([{"query": GRAPHQL, "variables": {"b": review_body()}}])},  # a GraphQL batch
    {"url": "https://api.github.com/graphql?variables=" + quote(json.dumps({"b": review_body()}), safe=""), "body": ""},
    {"body": review_body().lower()},  # the marker in another case
    # Review 2 of #1145 at 8f7d3f54: an inline mutation whose body string writes the marker in GraphQL escapes, which
    # no JSON or percent decoding reads - a `\u` escape, a braced `\u{...}` escape, and a block string with `\"""`
    # (a write to a GraphQL path, Review 1 of #1145 at 7577fab4)
    {**ON_GRAPHQL, "body": json.dumps({"query": INLINE.replace("MARKER", "\\u0041\\u0033\\u0038-REVIEW:v1")})},
    {**ON_GRAPHQL, "body": json.dumps({"query": INLINE.replace("MARKER", "\\u{41}38-REVIEW:v1")})},
    {**ON_GRAPHQL, "body": json.dumps({"query": INLINE.replace('"MARKER"', '"""A38-REV\\"""IEW:v1"""')})},
    {**ON_GRAPHQL, "body": json.dumps({"query": UPDATE})},  # a comment mutation whose text cannot be judged
    {"method": "put", "url": "https://API.GitHub.com/%67raphql", "body": json.dumps({"query": UPDATE})},
    {"method": "POST", "url": "https://api.github.com/" + quoted("%", 12), "body": json.dumps({"query": UPDATE})},
    # a write whose URL names no host to judge counts (fail closed)
    {"method": "POST", "url": "http://api.github.com/graphql", "body": json.dumps({"query": UPDATE})},
    {"method": "POST", "url": 7, "body": json.dumps({"query": UPDATE})},
]


UNDECODABLE = [
    {"body": '{"body": "a", "body": "b"}'},  # a key twice: which one a server keeps is unknown
    {"body": quoted(review_body(), 12)},  # escapes left after every round of decoding
    {"body": "[" * 100 + "]" * 100},  # nested deeper than the decoding walks
    {"url": "https://api.github.com/x?q=" + quoted("<x>", 12), "body": ""},
    # a JSON text inside a JSON string with a key twice: the body reads, its inner texts do not
    # (`label_names.graphql_texts` answers None)
    {"body": json.dumps({"variables": '{"body": "a", "body": "b"}'})},
]


@pytest.mark.parametrize("params", WEB_REVIEWS, ids=[str(index) for index in range(len(WEB_REVIEWS))])
def test_a_web_request_that_writes_a_review_in_any_encoding_is_named(params: dict[str, Any]) -> None:
    """Review 1 of #1145: the marker is found in every decoding `label_names` reads - JSON with `\\u` escapes, nested
    JSON texts and GraphQL variables, form fields and percent escapes, the query string - not by a substring search."""
    assert review_once.web_facts(params) == review_once.Facts(review=True)


def test_the_escaped_markers_escape_a_substring_search() -> None:
    """The bodies of the bypass Review 1 of #1145 named: no plain marker in them, the decoding finds it."""
    for params in (WEB_REVIEWS[2], WEB_REVIEWS[3], WEB_REVIEWS[4], WEB_REVIEWS[6]):
        assert "A38-REVIEW:v1" not in str(params["body"])


@pytest.mark.parametrize("params", UNDECODABLE, ids=[str(index) for index in range(len(UNDECODABLE))])
def test_a_web_request_that_does_not_decode_is_a_review_with_unknown_facts(params: dict[str, Any]) -> None:
    assert review_once.web_facts(params) == review_once.Facts(review=True)


SLACK = "Please comment on the permutation test results"
SLACK_API = {"method": "POST", "url": "https://slack.com/api/chat.postMessage"}
NOT_GRAPHQL_COMMENTS = [
    # Review 1 of #1145 at 7577fab4: `mutation` and `comment` outside a write to a GraphQL path, or `mutation` only
    # inside another word, is no review
    {**SLACK_API, "body": json.dumps({"text": SLACK})},
    {**SLACK_API, "body": json.dumps({"text": f"mutation {SLACK}"})},
    {"method": "GET", "url": "https://api.github.com/search/issues?q=mutation+comment", "body": ""},
    {"method": "GET", "url": "https://api.github.com/graphql?query=" + quote(UPDATE, safe=""), "body": ""},
    {**ON_GRAPHQL, "body": json.dumps({"query": f"query {{ x(text: {json.dumps(SLACK)}) }}"})},
    {"url": "https://api.github.com/graphql", "body": json.dumps({"query": UPDATE})},  # no method: a GET
    # the decision on the Linear case: a comment mutation reaches the A38 guard only through a GitHub API host
    {"method": "POST", "url": "https://api.linear.app/graphql", "body": json.dumps({"query": LINEAR})},
    {"method": "POST", "url": "https://ghe.example/api/graphql", "body": json.dumps({"query": UPDATE})},
]


@pytest.mark.parametrize("params", NOT_GRAPHQL_COMMENTS, ids=[str(index) for index in range(len(NOT_GRAPHQL_COMMENTS))])
def test_mutation_and_comment_outside_a_graphql_write_is_no_review(params: dict[str, Any]) -> None:
    assert review_once.web_facts(params) == review_once.NOT_A_REVIEW


def test_only_a_github_api_host_counts_the_configured_one_too() -> None:
    """`api.github.com` always, and the host of the GitHub API the runner is configured for (`GITHUB_API_URL`)."""
    linear = {"method": "POST", "url": "https://api.linear.app/graphql", "body": json.dumps({"query": LINEAR})}
    github = {**ON_GRAPHQL, "body": json.dumps({"query": GRAPHQL.replace("$b", '"hi"')})}
    enterprise = {"method": "POST", "url": "https://GHE.example/api/graphql", "body": json.dumps({"query": UPDATE})}
    configured = "https://ghe.example/api/v3"
    assert review_once.web_facts(linear, configured) == review_once.NOT_A_REVIEW
    assert review_once.web_facts(github) == review_once.Facts(review=True)
    assert review_once.web_facts(github, configured) == review_once.Facts(review=True)
    assert review_once.web_facts(enterprise, configured) == review_once.Facts(review=True)
    assert review_once.web_facts(enterprise) == review_once.NOT_A_REVIEW
    assert review_once.github_hosts(configured) == {"api.github.com", "ghe.example"}
    assert review_once.github_hosts(None) == review_once.github_hosts("http://[::1") == {"api.github.com"}
    field = register.review_field("web.request", enterprise, {}, workgroup_key=KEY, epoch=4, github_api_url=configured)
    assert field["review_once"]["review"] is True
    unconfigured = register.review_field("web.request", enterprise, {}, workgroup_key=KEY, epoch=4)
    assert unconfigured["review_once"]["review"] is False


def test_other_web_requests_are_no_review() -> None:
    assert review_once.web_facts({"body": "hello"}) == review_once.NOT_A_REVIEW
    assert review_once.web_facts({}) == review_once.NOT_A_REVIEW
    assert review_once.web_facts({"body": json.dumps({"body": "Looks good.", "n": [1, {"a": "b"}]})}) == (
        review_once.NOT_A_REVIEW
    )
    assert review_once.web_facts({"url": 7, "body": "title=A%20bug"}) == review_once.NOT_A_REVIEW
    query = 'query { repository(owner: "o", name: "r") { issue(number: 1) { comments(first: 1) { totalCount } } } }'
    assert review_once.web_facts({"body": json.dumps({"query": query})}) == review_once.NOT_A_REVIEW  # no mutation
    mutation = 'mutation { addStar(input: {starrableId: "R"}) { clientMutationId } }'
    assert review_once.web_facts({"body": json.dumps({"query": mutation})}) == review_once.NOT_A_REVIEW  # no comment


KEY = bytes(range(32))


def test_the_registration_field() -> None:
    """A review comment names its pull request as the link tag of repository and number under the workgroup key (the
    hub keeps one live review of a kind per pull request, head and result under it, `hub.review_claim`)."""
    noted = {review_once.DATA: {**facts(), "extra": 1}}
    params = {"repo": REPO, "number": 1105}
    found = register.review_field("github.comment", params, noted, workgroup_key=KEY, epoch=4)
    tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(KEY), REPO, 1105)
    assert found == {review_once.DATA: {**without_models(facts()), "pull": {"epoch": 4, "tag": tag}}}
    other = register.review_field("github.comment", {**params, "number": 1142}, noted, workgroup_key=KEY, epoch=4)
    assert other[review_once.DATA]["pull"]["tag"] != tag
    plain = {review_once.DATA: review_once.NOT_A_REVIEW.registration()}
    assert register.review_field("github.comment", params, plain, workgroup_key=KEY, epoch=4) == {
        review_once.DATA: {**without_models(review_once.NOT_A_REVIEW.registration()), "pull": None}
    }
    assert register.review_field("github.comment", params, {}, workgroup_key=KEY, epoch=4) == {}
    assert register.review_field("github.get_issue", params, noted, workgroup_key=KEY, epoch=4) == {}
    web = register.review_field("web.request", {"body": review_body()}, {}, workgroup_key=KEY, epoch=4)
    assert web == {
        review_once.DATA: {
            "review": True,
            "run": None,
            "head": None,
            "defects": None,
            "blocks_merge": None,
            "posted": None,
            "pull": None,
        }
    }


def test_the_hub_takes_the_facts_only_from_limits_api_3() -> None:
    assert review_once.hub_takes_facts({"limits": {"api": 3}})
    for desired in (None, {}, {"limits": {"api": 2}}, {"limits": {"api": True}}, {"limits": 3}):
        assert not review_once.hub_takes_facts(desired)


# --- the model of a Review 2 (ADR-1145 as amended 2026-12-19, #1839 and #1841) ---------------------------------------

POLICY = "model-policy-5-2"
"""The base's `review2_model` (ADR-1153 decision 3) in these tests."""
OTHER = "model-other-5-5"


def review2(defects: int = 0, models: tuple[object, ...] = (POLICY, POLICY), *, results: tuple[str, ...] = ()) -> str:
    """A Review 2 comment whose pass lanes name `models` as their `model_number` (None: the lane names none)."""
    lanes: list[dict[str, Any]] = []
    for index, (lane, model) in enumerate(zip(SECOND_LANES, models, strict=True)):
        result = results[index] if results else "pass"
        found = {**lane, "result": result}
        lanes.append(found if model is None else {**found, "model_number": model})
    data = {"schema": "a38-review/v1", "head": HEAD, "passes": 2, "defects": defects, "lanes": lanes}
    block = json.dumps(data, separators=(",", ":"))
    return f"EN:\nSecond review\nReady.\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"


def test_a_review_2_names_the_model_its_pass_lanes_name_alike() -> None:
    """#1839: the Review 2 of the policy model after one of another model with the same result - both models are read,
    so the hub tells them apart; lanes that name no model or not one alike leave it unknown."""
    posted = [
        comment(review2(models=(OTHER, OTHER)), 11),
        comment(review2(models=(OTHER, POLICY)), 12),  # not one alike: unknown
        comment(review2(models=(None, None)), 13),  # no model number: unknown
        comment(review2(models=("bad model", "bad model")), 14),  # outside the pattern: unknown
    ]
    found = read(Client(comments=posted), review2())
    assert found == facts(run="second", model=POLICY, posted=[held(11, model=OTHER), held(12), held(13), held(14)])
    # a lane that did not pass does not count; no pass lane at all names no model
    assert read(Client(comments=[]), review2(models=(POLICY, OTHER), results=("pass", "n_a")))["model"] == POLICY
    assert read(Client(comments=[]), review2(results=("n_a", "n_a")))["model"] is None
    assert read(Client(pull_fails=True), review2())["model"] == POLICY  # the block alone tells the model


def test_a_review_1_names_no_model() -> None:
    lanes = [{"id": "conformity-a", "result": "pass", "model_number": POLICY}]
    assert review_once.model_of({"lanes": lanes}, "first") is None
    assert review_once.model_of({"lanes": lanes}, "second") == POLICY
    assert review_once.model_of({"lanes": "none"}, "second") is None
    assert review_once.model_of({"lanes": [{"result": "pass", "model_number": ["x"]}]}, "second") is None
    lane = f'"id":"conformity-a","result":"pass","model_number":"{OTHER}"'
    first = review_body().replace('"id":"conformity-a"', lane)
    assert read(Client(comments=[comment(first, 15)]), first) == facts(posted=[held(15)])


def test_the_hub_takes_the_models_only_from_limits_api_7() -> None:
    assert review_once.hub_takes_models({"limits": {"api": 7}})
    assert review_once.hub_takes_models({"limits": {"api": 8}})
    for desired in (None, {}, {"limits": {"api": 6}}, {"limits": {"api": True}}, {"limits": 7}):
        assert not review_once.hub_takes_models(desired)


def test_the_registration_names_the_models_only_to_a_hub_that_takes_them() -> None:
    """Towards a hub below `limits.api` 7 the registration is exactly the one before this change: its `review_once`
    and its posted reviews refuse an unknown field."""
    noted = {review_once.DATA: facts(run="second", model=POLICY, posted=[held(11, model=OTHER)])}
    params = {"repo": REPO, "number": 1105}
    tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(KEY), REPO, 1105)
    newer = register.review_field("github.comment", params, noted, workgroup_key=KEY, epoch=4, models=True)
    assert newer == {review_once.DATA: {**noted[review_once.DATA], "pull": {"epoch": 4, "tag": tag}}}
    older = register.review_field("github.comment", params, noted, workgroup_key=KEY, epoch=4)
    assert older == {review_once.DATA: {**without_models(noted[review_once.DATA]), "pull": {"epoch": 4, "tag": tag}}}
    assert "model" not in older[review_once.DATA]
    assert older[review_once.DATA]["posted"] == [{"comment_id": 11, "defects": 0, "blocks_merge": None}]
    web = register.review_field("web.request", {"body": review_body()}, {}, workgroup_key=KEY, epoch=4, models=True)
    assert web[review_once.DATA]["model"] is None


def test_the_message_names_no_comment_of_another_model() -> None:
    """The hub's rule (`agent_hub.operations.reviews.other_model`): a posted Review 2 of another known model is no
    repetition, so the message does not name it; an unknown model on either side still names it (fail closed). Towards
    an older hub, which judges no model, the message stays as before."""
    other = facts(run="second", model=POLICY, posted=[held(11, model=OTHER)])
    claimed = review_once.message(other, REPO, 1, models=True)
    assert claimed.startswith("Not posted: another operation of this workgroup is already posting")
    assert claimed.endswith("(ADR-1145), or a Review 2 of another known model.")
    assert "#issuecomment-11" in review_once.message(other, REPO, 1)
    same = facts(run="second", model=POLICY, posted=[held(11, model=OTHER), held(12, model=POLICY)])
    assert "#issuecomment-12" in review_once.message(same, REPO, 1, models=True)
    unknown_posted = facts(run="second", model=POLICY, posted=[held(13)])
    assert "#issuecomment-13" in review_once.message(unknown_posted, REPO, 1, models=True)
    unknown_new = facts(run="second", posted=[held(14, model=OTHER)])
    assert "#issuecomment-14" in review_once.message(unknown_new, REPO, 1, models=True)
    first = facts(model=POLICY, posted=[held(15, model=OTHER)])  # a Review 1 names no model: the same comment
    assert "#issuecomment-15" in review_once.message(first, REPO, 1, models=True)


@pytest.mark.parametrize(("api", "models"), [(7, True), (6, False)])
def test_through_the_pipeline_the_models_go_only_to_a_hub_of_api_7(
    store_dsn: str, github: Double, monkeypatch: pytest.MonkeyPatch, api: int, models: bool
) -> None:
    """A Review 2 of the policy model after one of another model: the registration names both models to a hub of
    `limits.api` 7, none to an older hub; the refusal's message follows the rule of the hub it was sent to."""
    monkeypatch.setattr(text_gate, "review_models", lambda _request: _none())
    monkeypatch.setattr(text_gate, "judge", lambda *_args: _none())

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": api}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            pull = repo.pulls[1]
            head = repo.head_of(pull)
            assert head is not None
            earlier = world.add_comment(repo, 1, review2(models=(OTHER, OTHER)).replace(HEAD, head), pull.user)
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "review_duplicate"})
        params = {"repo": REPO, "number": 1, "body": review2().replace(HEAD, head), "a38_review": True}
        op = await kit.run(sid, "github.comment", params)
        assert (op.state, op.error_code) == ("rejected", "review_duplicate")
        (registration,) = kit.hub.requests
        sent = registration[review_once.DATA]
        posted = {"comment_id": earlier.id, "defects": 0, "blocks_merge": None}
        if models:
            assert (sent["model"], sent["posted"]) == (POLICY, [{**posted, "model": OTHER}])
        else:
            assert "model" not in sent
            assert sent["posted"] == [posted]
        assert op.answer is not None
        message = op.answer["error"]["message"]
        assert (f"#issuecomment-{earlier.id}" in message) is not models

    pipeline_run(store_dsn, github, body)


@pytest.mark.parametrize(("api", "sent"), [(3, True), (2, False)])
def test_the_registration_names_the_facts_to_a_hub_that_takes_them(
    store_dsn: str, github: Double, api: int, sent: bool
) -> None:
    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit.session()
        op = await kit.run(sid, "github.comment", {"repo": REPO, "number": 1, "body": "One sentence."})
        assert op.state == "succeeded", op.answer
        (registration,) = kit.hub.requests
        if sent:
            expected = without_models(review_once.NOT_A_REVIEW.registration())
            assert registration[review_once.DATA] == {**expected, "pull": None}
        else:
            assert review_once.DATA not in registration

    pipeline_run(store_dsn, github, body)


def test_through_the_pipeline_the_refusal_names_the_existing_comment(
    store_dsn: str, github: Double, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub answers `review_duplicate` only; the runner's answer to the session names the existing comment, and
    nothing is posted."""
    monkeypatch.setattr(text_gate, "review_models", lambda _request: _none())
    monkeypatch.setattr(text_gate, "judge", lambda *_args: _none())  # the comment gate has suites of its own

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 3}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            pull = repo.pulls[1]
            head = repo.head_of(pull)
            assert head is not None
            held = world.add_comment(repo, 1, review_body(head), pull.user)
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "review_duplicate"})
        params = {"repo": REPO, "number": 1, "body": review_body(head), "a38_review": True}
        op = await kit.run(sid, "github.comment", params)
        assert (op.state, op.error_code) == ("rejected", "review_duplicate")
        (registration,) = kit.hub.requests
        assert registration["local_check"] == "passed"  # the runner refuses nothing itself
        assert registration[review_once.DATA]["posted"] == [{"comment_id": held.id, "defects": 0, "blocks_merge": None}]
        assert op.answer is not None
        message = op.answer["error"]["message"]
        assert f"https://github.com/{REPO}/pull/1#issuecomment-{held.id}" in message
        assert message.startswith("Not posted: pull request octo-org/hello#1 already holds a Review 1 comment")
        assert not any(line.startswith("POST") and "comments" in line for line in github.paths())

    pipeline_run(store_dsn, github, body)


async def _none() -> Any:
    return frozenset()


CLAIMED = (
    f"Not posted: another operation of this workgroup is already posting (or just posted) this Review 1 comment for"
    f" head 8379f0420000 of pull request {REPO}#1105 with the same result (0 defects)."
)


def test_a_claim_of_another_operation_is_named_as_such() -> None:
    """Review 1 of #1145 at 3178c4b4: every fact read and no posted comment matched - the hub refused on its claim
    (`hub.review_claim`), which the message names instead of an unread fact."""
    for posted in ([], [held(4, 2)]):
        text = review_once.message(facts(posted=posted), REPO, 1105)
        assert text.startswith(CLAIMED)
        assert "could not be read" not in text


def test_through_the_pipeline_a_claimed_review_names_the_other_operation(
    store_dsn: str, github: Double, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub refuses on its claim (two registrations close together): the pre-check read no posted review, so the
    answer says that another operation is posting it."""
    monkeypatch.setattr(text_gate, "review_models", lambda _request: _none())
    monkeypatch.setattr(text_gate, "judge", lambda *_args: _none())

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 3}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            head = repo.head_of(repo.pulls[1])
            assert head is not None
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "review_duplicate"})
        op = await kit.run(
            sid, "github.comment", {"repo": REPO, "number": 1, "body": review_body(head), "a38_review": True}
        )
        assert (op.state, op.error_code) == ("rejected", "review_duplicate")
        (registration,) = kit.hub.requests
        assert registration[review_once.DATA]["posted"] == []
        assert op.answer is not None
        assert op.answer["error"]["message"].startswith(
            "Not posted: another operation of this workgroup is already posting (or just posted) this Review 1 comment"
            f" for head {head[:12]} of pull request {REPO}#1 with the same result (0 defects)."
        )

    pipeline_run(store_dsn, github, body)


def test_the_message_names_the_comment_or_says_what_could_not_be_read() -> None:
    named = review_once.message(facts(posted=[held(FIRST, blocks_merge=True)]), REPO, 1105)
    assert named == (
        f"Not posted: pull request {REPO}#1105 already holds a Review 1 comment for head 8379f0420000 with the same"
        f" result (0 defects): https://github.com/{REPO}/pull/1105#issuecomment-{FIRST}. A review comment of a kind is"
        " posted once per head of a pull request; a new one only for a new head or with another result: another number"
        " of defects, for Review 2 also another blocks_merge (ADR-1145)."
    )
    second = review_once.message(facts(run="second", defects=2, posted=[held(9, None)]), REPO, 1)
    assert "a Review 2 comment" in second
    assert "#issuecomment-9" in second
    assert "(2 defects, blocks_merge null)" in second


def test_the_message_of_a_review_2_names_its_blocks_merge() -> None:
    """Review 2 of #1145 at d8af2d57: a posted Review 2 with the same `defects` but another `blocks_merge` is not the
    comment the refusal names; one with the same result is."""
    blocking, clearing = held(9, 2, True), held(10, 2, False)
    again = facts(run="second", defects=2, blocks_merge=False, posted=[blocking, clearing])
    text = review_once.message(again, REPO, 1)
    assert "#issuecomment-10" in text
    assert "with the same result (2 defects, blocks_merge false)" in text
    claimed = review_once.message({**again, "posted": [blocking]}, REPO, 1)
    assert claimed.startswith("Not posted: another operation of this workgroup is already posting")
    assert "(2 defects, blocks_merge false)" in claimed
    for unknown in (facts(posted=None), facts(head=None), facts(defects=None), facts(run=None), None):
        text = review_once.message(unknown, REPO, 1105)
        assert text.startswith(f"Not posted: whether pull request {REPO}#1105 already holds this")
        assert len(text) <= 1024
        assert text.isascii()
        assert text.isprintable()


def test_an_older_guest_reads_review_duplicate_as_params_invalid() -> None:
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "review_duplicate", "message": "m"}}
    assert guest_features.without_review_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_review_codes({"status": "ok"}) == {"status": "ok"}
    assert guest_features.code_for("review_duplicate", forks=True, moves=True, reviews=False) == "params_invalid"
    assert guest_features.code_for("review_duplicate", forks=True, moves=True) == "review_duplicate"
    assert guest_features.review_code(None) is None
    assert guest_features.REVIEWS.name == "ADR-1145"


def test_the_operation_answer_of_an_older_guest_names_params_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    everything = [path.stem for path in (ROOT / "src/agent_guest/contract_changes").glob("*.json")]
    changes = {"vm-old": [name for name in everything if name != "ADR-1145"], "vm-new": everything}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    refused = {"operation_id": "o", "status": "rejected", "error": {"code": "review_duplicate", "message": "m"}}
    nothing: Any = None
    old = asyncio.run(guest_features.answer_for(nothing, "vm-old", refused))
    assert old["error"] == {"code": "params_invalid", "message": "m"}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", refused)) == refused


# --- the label `ci` before the platform's Review 1, and the gate when `ci` comes later --------------------------------


class Hub:
    """A mocked GitHub for the executors: one pull request, its labels and the writes."""

    def __init__(
        self,
        *,
        draft: bool = True,
        labels: tuple[str, ...] = (),
        state: str = "open",
        head: object = HEAD,
        role: str = "push",
    ) -> None:
        self.draft, self.labels, self.state, self.head = draft, list(labels), state, head
        self.title = "T"
        self.role = role
        """The author's role in the repository (`GET /repos/{r}` `permissions`): `push`, or `pull` (the role read)."""
        self.writes: list[tuple[str, str, Any]] = []
        self.by: list[tuple[str, str, str]] = []
        """Every write with the token that sent it: `t` the author's, `app` the company App's."""
        self.refuse: dict[str, int] = {}
        self.refuse_app: dict[str, int] = {}
        self.reads: list[str] = []
        """Every read of the pull request, as `GET <path>`."""

    def pull(self) -> dict[str, Any]:
        return {
            "number": 1105,
            "state": self.state,
            "draft": self.draft,
            "title": self.title,
            "html_url": f"https://github.com/{REPO}/pull/1105",
            "node_id": "PR_1",
            "labels": [{"name": name} for name in self.labels],
            "head": None if self.head is None else {"sha": self.head},
            "base": {"ref": "develop", "repo": {"default_branch": "develop"}},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        refuse = self.refuse_app if token == "app" else self.refuse
        if path in refuse:
            return httpx.Response(refuse[path], json={"message": "refused"})
        if method == "GET" and path == f"/repos/{REPO}/pulls/1105":
            self.reads.append(f"GET {path}")
            return httpx.Response(200, json=self.pull())
        if method == "GET" and path == f"/repos/{REPO}":
            return httpx.Response(200, json={"permissions": {"pull": True, self.role: True}})
        body = json.loads(request.content) if request.content else None
        self.writes.append((method, path, body))
        self.by.append((method, path, token))
        return self.write(path, body)

    def write(self, path: str, body: Any) -> httpx.Response:
        if path.startswith(f"/repos/{REPO}/issues/1105/labels/"):
            gone = unquote(path.rsplit("/", 1)[1])
            self.labels = [name for name in self.labels if name != gone]
            return httpx.Response(200, json=[{"name": name} for name in self.labels])
        if path == f"/repos/{REPO}/issues/1105/labels":
            self.labels += [name for name in body["labels"] if name not in self.labels]
            return httpx.Response(200, json=[{"name": name} for name in self.labels])
        if path == f"/repos/{REPO}/issues/1105":
            self.labels = list(body.get("labels", self.labels))
            return httpx.Response(200, json={})
        if path == f"/repos/{REPO}/pulls/1105":  # GitHub answers the whole pull request after the change
            self.title = str(body.get("title", self.title))
            return httpx.Response(200, json=self.pull())
        if path.endswith("/dispatches"):
            return httpx.Response(204)
        url = f"https://github.com/{REPO}/pull/1105#issuecomment-1"
        return httpx.Response(201, json={"id": 1, "html_url": url})


def client_of(handle: Hub, token: str = "t") -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.mock",
        web_url="https://web.mock",
        token=token,
        wall=lambda: 0.0,
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(handle),
    )


COMPANY_APP = app.App(
    app_id=1, slug="dfx-agent", private_key="k", installations=((9, "octo-org"),), login="b", user_id=2
)


OTHER_APP = app.App(
    app_id=3, slug="other-app", private_key="k", installations=((8, "someone-else"),), login="o", user_id=4
)


TASK_ORG, OTHER_ORG = "01a20964-0000-7000-8000-00000000000a", "01a20964-0000-7000-8000-00000000000b"
"""The organization of the operation's task (`ctx.session.org_id`) and another organization on the same device."""
FOREIGN_APP = app.App(
    app_id=5, slug="foreign-app", private_key="k", installations=((7, "octo-org"),), login="f", user_id=6
)
"""Another organization's App whose installation names the same GitHub owner as `COMPANY_APP`."""
SESSION = SimpleNamespace(org_id=TASK_ORG, wg_id="01a20964-0000-7000-8000-0000000000c1")


def record_of(made: app.App, org: str = TASK_ORG) -> Any:
    return SimpleNamespace(id=f"record-{made.app_id}", owner=org, owner_kind=identities.ORG)


def device_apps(
    monkeypatch: pytest.MonkeyPatch, found: Sequence[app.App | tuple[app.App, str]], *, rules: bool = True
) -> None:
    """The company records of the device hold the Apps `found` (`approval_gate.app_records`; an App alone is the task's
    own organization's, `(App, org)` another's); `labeller.company_app` chooses among them by the owner
    (`approval_gate.app_for`) and by the identity rules (`identity.usable`, here with the task owner an active member,
    every record enabled and opening, so only the organization decides)."""
    records = [(record_of(*item), item[0]) if isinstance(item, tuple) else (record_of(item), item) for item in found]

    async def app_records(_context: Any) -> list[tuple[Any, app.App]]:
        return list(records)

    async def loaded(_context: Any) -> object:
        return object()

    async def usable_in(context: Any, book: Any, record: Any, *, user: str, session: Any) -> str | None:
        return identity.usable(
            context, book, record.owner, record.owner_kind, user=user, org_id=session.org_id, enabled=True
        )

    async def opens(*_args: Any, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr(approval_gate, "app_records", app_records)
    if not rules:  # no App names the owner: the identity rules are never asked
        return
    monkeypatch.setattr(identity, "person", lambda _operation: "01a2091c-0000-7000-8000-0000000000d1")
    monkeypatch.setattr(identity, "loaded", loaded)
    monkeypatch.setattr(identity, "private", lambda _book, _org: False)
    monkeypatch.setattr(identity, "member", lambda _book, _org, _user: True)
    monkeypatch.setattr(identity, "operator_org", lambda _context: None)
    monkeypatch.setattr(identity, "usable_in", usable_in)
    monkeypatch.setattr(identity, "opens", opens)


@pytest.fixture(autouse=True)
def no_company_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """No company App on the device unless a test names one (`with_company_app`)."""
    device_apps(monkeypatch, [OTHER_APP], rules=False)


def with_company_app(monkeypatch: pytest.MonkeyPatch, hub: Hub, opened: list[app.Scope]) -> None:
    """The company App `dfx-agent` is on the device (beside an App of another owner): its client is an installation
    token (`app`) on the same `hub`."""

    @asynccontextmanager
    async def app_client(_context: Any, chosen: app.App, scope: app.Scope) -> AsyncIterator[GitHubClient]:
        assert chosen is COMPANY_APP
        opened.append(scope)
        async with client_of(hub, "app") as made:
            made.company_app = chosen.slug
            yield made

    device_apps(monkeypatch, [OTHER_APP, COMPANY_APP])
    monkeypatch.setattr(ops, "app_client", app_client)


def checked(run: str = "first") -> a38.Checked:
    return a38.Checked(CommentCheck([], run, HEAD))


def label_wanted(hub: Hub, body: str, run: str = "first") -> bool:
    async def main() -> bool:
        async with client_of(hub) as client:
            return await comments.label_wanted(client, REPO, 1105, checked(run), body)

    return asyncio.run(main())


def add_label(hub: Hub, token: str = "app", who: str = "dfx-agent") -> None:
    async def main() -> None:
        async with client_of(hub, token) as client:
            await comments.add_label(client, who, REPO, 1105)

    asyncio.run(main())


LABEL = ("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": ["ci"]})


def test_the_platform_s_clean_review_1_on_a_draft_gets_ci_first() -> None:
    hub = Hub()
    assert label_wanted(hub, review_body()) is True
    assert hub.writes == []  # the reading decides, the writer writes
    add_label(hub)
    assert hub.by == [(*LABEL[:2], "app")]
    assert hub.labels == ["ci"]


@pytest.mark.parametrize(
    ("hub", "body", "run"),
    [
        (Hub(labels=(" CI ",)), review_body(), "first"),  # the draft carries ci already
        (Hub(draft=False), review_body(), "first"),  # no draft: the gate needs no label
        (Hub(state="closed"), review_body(), "first"),
        (Hub(), review_body(defects=2), "first"),  # a Review 1 with defects starts nothing (ADR-983)
        (Hub(), review_body(second=True), "second"),  # Review 2
        (Hub(), "no block", "first"),
        # Review 2 of #1145 at 8f7d3f54: a Review 1 of an ancestor head, which the guard counts after markdown-only
        # commits; the gate counts only a comment of the current head, and ADR-983 lets `ci` through only then
        (Hub(), review_body(OLDER), "first"),
        (Hub(head=None), review_body(), "first"),  # a pull request without a readable head
    ],
)
def test_no_label_where_the_gate_would_not_start_or_ci_is_there(hub: Hub, body: str, run: str) -> None:
    assert label_wanted(hub, body, run) is False
    assert hub.writes == []


@pytest.mark.parametrize("status", [403, 409, 422])
def test_a_refused_label_posts_nothing_and_names_the_step_and_the_status(status: int) -> None:
    """The order would be wrong again: the operation fails and the comment is not posted; the failure names the
    step, the writer and GitHub's status (the incident of 2026-12-22 answered only "GitHub refused the request.")."""
    hub = Hub()
    hub.refuse_app[f"/repos/{REPO}/issues/1105/labels"] = status
    with pytest.raises(OperationFailed) as failed:
        add_label(hub)
    assert failed.value.code == "upstream_error"
    assert failed.value.message is not None
    assert failed.value.message.startswith(
        f"Label ci refused by dfx-agent: POST /repos/{{r}}/issues/*/labels answered HTTP {status} ("
    )
    assert failed.value.message.endswith("): refused.")
    assert hub.writes == []


def review_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check(*_args: Any) -> a38.Checked:
        return checked()

    monkeypatch.setattr(a38, "check", check)
    monkeypatch.setattr(a38, "finish", lambda *_args: {"run": "first"})


COMMENT = ("POST", f"/repos/{REPO}/issues/1105/comments")


def test_an_author_with_the_role_read_gets_the_label_from_the_company_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The production incident of 2026-12-22 (#1920, #1924, #1925, #1952, #2010): authors with the role read in the
    repository may comment, but GitHub refused their account the label, so no Review 1 of theirs was posted. Now the
    company App `dfx-agent` sets the label, then the author's account posts the comment - in that order."""
    hub = Hub(role="pull")
    hub.refuse[f"/repos/{REPO}/issues/1105/labels"] = 403  # the author's account may not label
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    review_ok(monkeypatch)
    log: list[str] = []
    result = post(hub, comment_ctx(log))
    assert result["comment_id"] == 1
    assert hub.by == [(*LABEL[:2], "app"), (*COMMENT, "t")]
    assert hub.labels == ["ci"]
    assert opened == [app.Scope(labeller.LABEL_TYPE, REPO)]
    # least privilege: a label of a pull request is `pull_requests` write, nothing more (`app.ON_PULL`)
    assert app.wanted(labeller.LABEL_TYPE) == dict(app.ON_PULL)
    assert log == ["runner.github a38_review operation_id=op label=ci by=dfx-agent\n"]


@pytest.mark.parametrize("may_label", [True, False])
def test_the_label_of_a_review_1_is_always_the_company_app_s(monkeypatch: pytest.MonkeyPatch, may_label: bool) -> None:
    """The owner's decision of 2026-12-22: also an author who may label gets the label from the App."""
    hub = Hub(role="pull" if not may_label else "push")
    with_company_app(monkeypatch, hub, [])
    review_ok(monkeypatch)
    ctx = comment_ctx([])
    ctx.data = {labeller.MAY_LABEL: may_label}
    post(hub, ctx)
    assert hub.by == [(*LABEL[:2], "app"), (*COMMENT, "t")]


@pytest.mark.parametrize(
    ("apps", "reason"),
    [([], labeller.NO_INSTALLATION), ([OTHER_APP], labeller.NO_INSTALLATION), (None, labeller.RECORDS_UNREADABLE)],
)
def test_without_the_company_app_the_review_1_fails_visibly_and_posts_nothing(
    monkeypatch: pytest.MonkeyPatch, apps: list[app.App] | None, reason: str
) -> None:
    """Review 1 of #2050: no silent fall back to the author's account, which may not label (KONZEPT E-76); an App of
    another owner is no App for this repository (`approval_gate.app_for`); a store of records that does not read names
    its reason and logs the error."""
    hub = Hub(role="pull")
    if apps is None:

        async def unreadable(_context: Any) -> list[tuple[Any, app.App]]:
            raise psycopg.OperationalError("down")

        monkeypatch.setattr(approval_gate, "app_records", unreadable)
    else:
        device_apps(monkeypatch, apps)
    review_ok(monkeypatch)
    log: list[str] = []
    with pytest.raises(OperationFailed) as failed:
        post(hub, comment_ctx(log))
    assert failed.value.code == "upstream_error"
    assert failed.value.message == (
        "Label ci: the company App must write them, and there is no company App for octo-org on this device"
        f" ({reason}); nothing was changed in {REPO}."
    )
    assert hub.writes == []
    expected = ["runner.github labeller apps_unreadable error=OperationalError\n"] if apps is None else []
    assert log == expected


def test_another_organizations_app_never_writes_the_label_of_a_review_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2050 at a1e7d3d: an App of another organization on the same device whose installation names the
    repository's owner is no App of this task (`identity.usable`: the record's owner is not the task's organization);
    the Review 1 fails visibly and nothing is written."""
    hub = Hub(role="pull")
    device_apps(monkeypatch, [(FOREIGN_APP, OTHER_ORG)])
    review_ok(monkeypatch)
    with pytest.raises(OperationFailed) as failed:
        post(hub, comment_ctx([]))
    assert failed.value.message == (
        "Label ci: the company App must write them, and there is no company App for octo-org on this device"
        f" ({labeller.NOT_THIS_ORGANIZATION}); nothing was changed in {REPO}."
    )
    assert hub.writes == []


def no_app_message(reason: str) -> str:
    return (
        "Label ci: the company App must write them, and there is no company App for octo-org on this device"
        f" ({reason}); nothing was changed in {REPO}."
    )


@pytest.mark.parametrize("refusal", ["revoked", "owner_unknown", "does_not_open"])
def test_the_task_s_own_app_whose_record_may_not_act_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """Review 1 of #2050 at 26d732c: the task's own App names the owner, but the identity rules refuse its record -
    a revoked author (`identity.unverifiable`), a task owner who is not known (`identity.person`), a record that does
    not open (`identity.opens` False): `not_this_organization`, nothing written."""
    hub = Hub(role="pull")
    device_apps(monkeypatch, [COMPANY_APP])
    if refusal == "owner_unknown":

        def person(_operation: Any) -> str:
            raise CheckFailed("identity_forbidden", message="unknown")

        monkeypatch.setattr(identity, "person", person)
    else:

        async def opens(_context: Any, _operation: Any, record: Any, **_kw: Any) -> bool:
            if refusal == "revoked":
                raise identity.unverifiable(record.id, record.owner)
            return False

        monkeypatch.setattr(identity, "opens", opens)
    review_ok(monkeypatch)
    with pytest.raises(OperationFailed) as failed:
        post(hub, comment_ctx([]))
    assert failed.value.message == no_app_message(labeller.NOT_THIS_ORGANIZATION)
    assert hub.writes == []


def test_a_record_that_does_not_open_is_passed_over_for_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop of `company_app` moves on: a record of the task's organization that does not open comes first, the
    task's own App after it writes the label."""
    hub = Hub(role="pull")
    with_company_app(monkeypatch, hub, [])
    device_apps(monkeypatch, [(FOREIGN_APP, TASK_ORG), COMPANY_APP])
    asked: list[str] = []

    async def opens(_context: Any, _operation: Any, record: Any, **_kw: Any) -> bool:
        asked.append(record.id)
        return bool(record.id == record_of(COMPANY_APP).id)

    monkeypatch.setattr(identity, "opens", opens)
    review_ok(monkeypatch)
    post(hub, comment_ctx([]))
    assert asked == [record_of(FOREIGN_APP).id, record_of(COMPANY_APP).id]
    assert hub.by == [(*LABEL[:2], "app"), (*COMMENT, "t")]


@pytest.mark.parametrize("failing", ["loaded", "usable_in"])
def test_an_unreadable_store_behind_the_identity_rules_is_records_unreadable(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    hub = Hub(role="pull")
    device_apps(monkeypatch, [COMPANY_APP])

    async def down(*_args: Any, **_kw: Any) -> Any:
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(identity, failing, down)
    review_ok(monkeypatch)
    log: list[str] = []
    with pytest.raises(OperationFailed) as failed:
        post(hub, comment_ctx(log))
    assert failed.value.message == no_app_message(labeller.RECORDS_UNREADABLE)
    assert hub.writes == []
    assert log == ["runner.github labeller apps_unreadable error=OperationalError\n"]


def test_the_task_s_own_app_is_chosen_beside_another_organizations(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull")
    with_company_app(monkeypatch, hub, [])
    device_apps(monkeypatch, [(FOREIGN_APP, OTHER_ORG), COMPANY_APP])  # the foreign one first: skipped
    review_ok(monkeypatch)
    post(hub, comment_ctx([]))
    assert hub.by == [(*LABEL[:2], "app"), (*COMMENT, "t")]


def test_a_posted_comment_whose_answer_is_no_object_keeps_its_label(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2050 at a1e7d3d: the comment is posted (201) but its answer is no object - the label stays (the
    Review 1 exists), and the operation fails `upstream_error` (`ops.obj` after the label's `try`)."""
    hub = Hub(role="pull")
    with_company_app(monkeypatch, hub, [])
    review_ok(monkeypatch)
    original = hub.write

    def write(path: str, body: Any) -> httpx.Response:
        if path == COMMENT[1]:
            return httpx.Response(201, json=["not", "an", "object"])
        return original(path, body)

    hub.write = write  # type: ignore[method-assign]
    log: list[str] = []
    with pytest.raises(GitHubError) as failed:
        post(hub, comment_ctx(log))
    assert failed.value.kind == "invalid_response"
    assert ops.failure(failed.value).code == "upstream_error"  # the executor's mapping (`ops.executor`)
    assert hub.by == [(*LABEL[:2], "app"), (*COMMENT, "t")]
    assert hub.labels == ["ci"]
    assert not any("label_back" in line for line in log)


def test_an_app_client_writes_the_label_itself() -> None:
    """The operation's client is already a company App's (a company account): it writes its own label."""
    hub = Hub()

    async def main() -> tuple[bool, str]:
        async with client_of(hub, "app") as own:
            own.company_app = "dfx-agent"
            ctx: Any = SimpleNamespace(data={}, context=None, operation=SimpleNamespace(id="op"))
            async with labeller.labeller(ctx, own, REPO, comments.STEP, always=True) as (writer, who):
                return writer is own, who

    assert asyncio.run(main()) == (True, "dfx-agent")


def test_a_retryable_refusal_of_a_step_stays_retryable() -> None:
    error = GitHubError("server_error", status=502, retryable=True, call="POST /x")
    assert labeller.refused(comments.STEP, "dfx-agent", error) is error


@pytest.mark.parametrize(
    ("permissions", "expected"),
    [
        ({"pull": True, "triage": True}, True),
        ({"pull": True, "push": True}, True),
        ({"maintain": True}, True),
        ({"admin": True}, True),
        ({"pull": True}, False),
        (None, False),
    ],
)
def test_the_pre_check_names_whether_the_account_may_label(
    monkeypatch: pytest.MonkeyPatch, permissions: dict[str, bool] | None, expected: bool
) -> None:
    """Review 1 of #2050 (REVIEW.md E-93): the executor reads no `GET /repos/{r}` of its own; the pre-check's read of
    the repository names the fact (`labeller.MAY_LABEL`) for the types that may write labels, and for no other."""
    answer = {"full_name": REPO} if permissions is None else {"full_name": REPO, "permissions": permissions}

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer)

    @asynccontextmanager
    async def identity_client(*_args: Any) -> AsyncIterator[GitHubClient]:
        async with client_of(handle) as client:  # type: ignore[arg-type]
            yield client

    monkeypatch.setattr(ops, "identity_client", identity_client)
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(data=dict))

    def run(op_type: str) -> dict[str, object]:
        request: Any = SimpleNamespace(
            params={"repo": REPO}, operation=SimpleNamespace(type=op_type), context=None, settings=None
        )
        return dict(asyncio.run(precheck.repo_access(request)).data)

    assert run("github.comment") == {labeller.MAY_LABEL: expected}
    assert run("github.update_pull_request") == {labeller.MAY_LABEL: expected}
    assert run("github.get_pull_request") == {}


def test_the_company_app_takes_its_label_back_when_the_comment_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull")
    hub.refuse[f"{COMMENT[1]}"] = 422
    with_company_app(monkeypatch, hub, [])
    review_ok(monkeypatch)
    log: list[str] = []
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(_executed(hub, comment_ctx(log)))
    assert hub.by == [(*LABEL[:2], "app"), (*UNLABEL[:2], "app")]
    assert hub.labels == []
    assert failed.value.message is not None
    assert failed.value.message.startswith(
        "GitHub refused the request: POST /repos/{r}/issues/*/comments answered HTTP"
    )
    assert log[:2] == [
        "runner.github a38_review operation_id=op label=ci by=dfx-agent\n",
        "runner.github a38_review operation_id=op label_back=removed by=dfx-agent\n",
    ]


def test_a_label_the_company_app_is_refused_names_the_app_and_posts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull")
    hub.refuse_app[f"/repos/{REPO}/issues/1105/labels"] = 403
    with_company_app(monkeypatch, hub, [])
    review_ok(monkeypatch)
    with pytest.raises(OperationFailed) as failed:
        post(hub, comment_ctx([]))
    assert failed.value.message == (
        "Label ci refused by dfx-agent: POST /repos/{r}/issues/*/labels answered HTTP 403 (forbidden): refused."
    )
    assert hub.by == []


async def _executed(hub: Hub, ctx: Any) -> dict[str, Any]:
    """The comment through `ops.executor` with the author's client, as the pipeline runs it."""

    @asynccontextmanager
    async def data_client(*_args: Any) -> AsyncIterator[GitHubClient]:
        async with client_of(hub) as client:
            yield client

    original = ops.data_client
    ops.data_client = data_client  # type: ignore[assignment]
    try:
        return await comments.execute(ctx)
    finally:
        ops.data_client = original


def comment_ctx(log: list[str]) -> Any:
    return SimpleNamespace(
        params={"repo": REPO, "number": 1105, "body": review_body(), "a38_review": True},
        data={},
        operation=SimpleNamespace(id="op"),
        session=SESSION,
        context=SimpleNamespace(log=SimpleNamespace(write=log.append)),
    )


def post(hub: Hub, ctx: Any) -> dict[str, Any]:
    async def main() -> dict[str, Any]:
        async with client_of(hub) as client:
            return await comments.comment(ctx, client)

    return asyncio.run(main())


def test_the_executor_sets_the_label_after_the_guard_check_and_before_it_posts(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-983 as amended by ADR-1145: `ci` comes only after the A38 guard check of that very comment passed for the
    current head, and immediately before the comment - never the comment first (the order problem of #1142)."""
    hub = Hub()
    order: list[str] = []
    with_company_app(monkeypatch, hub, [])

    async def check(*_args: Any) -> a38.Checked:
        order.append(f"check writes={len(hub.writes)}")
        return checked()

    monkeypatch.setattr(a38, "check", check)
    monkeypatch.setattr(a38, "finish", lambda *_args: {"run": "first"})
    log: list[str] = []
    result = post(hub, comment_ctx(log))
    assert result["comment_id"] == 1
    assert order == ["check writes=0"]  # nothing was written before the guard check passed
    assert [write[:2] for write in hub.writes] == [LABEL[:2], ("POST", f"/repos/{REPO}/issues/1105/comments")]
    assert log == ["runner.github a38_review operation_id=op label=ci by=dfx-agent\n"]


def test_a_comment_the_guard_would_not_count_gets_no_label(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal of the guard check (another head, not the author, model lanes that do not match) sets no `ci` and
    posts nothing: the label never comes without a defect-free Review 1 of the current head (ADR-983)."""
    hub = Hub()

    async def check(*_args: Any) -> a38.Checked:
        raise OperationFailed("params_invalid", message=a38.REFUSED + "review head does not match")

    monkeypatch.setattr(a38, "check", check)
    with pytest.raises(OperationFailed):
        post(hub, comment_ctx([]))
    assert hub.writes == []
    assert hub.labels == []


UNLABEL = ("DELETE", f"/repos/{REPO}/issues/1105/labels/ci", None)


@pytest.mark.parametrize(("removal", "outcome"), [(None, "removed"), (403, "refused:forbidden")])
def test_a_comment_that_fails_after_the_label_takes_the_label_back(
    monkeypatch: pytest.MonkeyPatch, removal: int | None, outcome: str
) -> None:
    """Review 1 of #1145: the label was added, then GitHub refused the comment - `ci` must not stay without its Review 1
    (ADR-983), so it is removed again (`DELETE …/labels/ci`) and logged; the comment's failure stays the operation's."""
    hub = Hub()
    hub.refuse[f"/repos/{REPO}/issues/1105/comments"] = 422
    if removal is not None:
        hub.refuse_app[UNLABEL[1]] = removal
    with_company_app(monkeypatch, hub, [])

    async def check(*_args: Any) -> a38.Checked:
        return checked()

    monkeypatch.setattr(a38, "check", check)
    log: list[str] = []
    with pytest.raises(GitHubError):
        post(hub, comment_ctx(log))
    expected = [LABEL, UNLABEL] if removal is None else [LABEL]
    assert hub.writes == expected
    assert hub.labels == ([] if removal is None else ["ci"])
    assert log == [
        "runner.github a38_review operation_id=op label=ci by=dfx-agent\n",
        f"runner.github a38_review operation_id=op label_back={outcome} by=dfx-agent\n",
    ]


def test_a_failed_comment_without_a_label_of_its_own_removes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(labels=("ci",))  # a person's `ci`: not the executor's to take back
    hub.refuse[f"/repos/{REPO}/issues/1105/comments"] = 422

    async def check(*_args: Any) -> a38.Checked:
        return checked()

    monkeypatch.setattr(a38, "check", check)
    with pytest.raises(GitHubError):
        post(hub, comment_ctx([]))
    assert hub.writes == []
    assert hub.labels == ["ci"]


def update(
    hub: Hub, params: dict[str, Any], *, checked: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    log: list[str] = []
    ctx = SimpleNamespace(
        params={"repo": REPO, "number": 1105, **params},
        # the pre-check's facts (`precheck.repo_access`), and those it kept with the checks (the pipeline's `ctx.data`)
        data={labeller.MAY_LABEL: hub.role != "pull", **((checked or {}).get("data") or {})},
        operation=SimpleNamespace(id="op", checked=checked),
        session=SESSION,
        attempt=1,  # the executor's first attempt (`pull_update.hub_may_answer`)
        # a device before its first sync (`sync.runtime`: no identity): the hub is never asked, GitHub answers step 1
        context=SimpleNamespace(log=SimpleNamespace(write=log.append), identity=None),
    )

    async def main() -> dict[str, Any]:
        async with client_of(hub) as client:
            return await pull_update.update_pull_request(ctx, client)  # type: ignore[arg-type]

    return asyncio.run(main()), log


DISPATCH = (
    "POST",
    f"/repos/{REPO}/actions/workflows/ci-after-review-1.yml/dispatches",
    {"ref": "develop", "inputs": {"pr": "1105"}},
)


def test_ci_added_after_the_review_1_comment_starts_the_gate() -> None:
    """The cause of #1105: the label after the comment started nothing; now the update dispatches the gate, which
    reads the Review 1 comment of the head itself - no second comment."""
    hub = Hub()
    result, log = update(hub, {"labels": ["bug", " CI "]})
    assert result["labels"] == ["bug", " CI "]
    assert hub.writes == [("PATCH", f"/repos/{REPO}/issues/1105", {"labels": ["bug", " CI "]}), DISPATCH]
    assert log == ["runner.github gate operation_id=op pr=1105 gate=dispatched\n"]


@pytest.mark.parametrize(
    ("hub", "labels"),
    [
        (Hub(labels=("ci",)), ["ci", "bug"]),  # ci kept: the gate ran when it came
        (Hub(), ["bug"]),  # no ci
        (Hub(draft=False), ["ci"]),  # no draft: the Review 1 comment started the gate without the label
        (Hub(state="closed"), ["ci"]),
    ],
)
def test_no_gate_without_a_new_ci_on_an_open_draft(hub: Hub, labels: list[str]) -> None:
    _result, log = update(hub, {"labels": labels})
    assert not any(write[1].endswith("/dispatches") for write in hub.writes)
    assert log == []


def test_a_title_change_dispatches_nothing() -> None:
    hub = Hub()
    _result, log = update(hub, {"title": "New"})
    assert not any(write[1].endswith("/dispatches") for write in hub.writes)
    assert log == []


def label_facts(**detail: Any) -> dict[str, Any]:
    """The operation's checks as the pre-check keeps them for a new `ci` (`text_gate.checked`: `label_ci.DATA`, the
    registration, and `label_ci.DETAIL`, the facts behind a refusal)."""
    registration = {"requested": True, "present": False, "review1": True}
    return {"data": {label_ci.DATA: registration, label_ci.DETAIL: {"head": HEAD, **detail}}}


@pytest.mark.parametrize("role", ["push", "pull"])
def test_while_the_records_decide_a_new_ci_starts_no_gate(monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, the inventory entry of the label `ci`): the gate
    reads the Review 1 comment and starts nothing while the records decide, so the update sends no dispatch - neither
    with the author's account nor with the company App - and reads nothing at GitHub for it; the labels are written as
    always, and the hub's flow starts the light checks on the Review 1 record."""
    hub = Hub(role=role, labels=("bug",))
    with_company_app(monkeypatch, hub, [])
    result, log = update(hub, {"labels": ["bug", " CI "], "title": "New"}, checked=label_facts(records=True))
    assert result["labels"] == ["bug", " CI "]
    assert not any(write[1].endswith("/dispatches") for write in hub.writes)
    assert log == ["runner.github gate operation_id=op pr=1105 gate=records\n"]


@pytest.mark.parametrize("records", [True, False], ids=["records", "comments"])
def test_while_the_records_decide_nothing_is_read_for_the_gate(records: bool) -> None:
    """A label replacement without a text: GitHub's answer of the issue names the result but not the default branch.
    While the comments decide, the gate needs it and step 5 reads the pull request; while the records decide, no gate
    starts, so nothing is read for it."""
    hub = Hub()
    original = hub.write

    def write(path: str, body: Any) -> httpx.Response:
        if path == f"/repos/{REPO}/issues/1105":
            hub.labels = list(body["labels"])
            fields = {name: value for name, value in hub.pull().items() if name in pull_update.ISSUE_FIELDS}
            return httpx.Response(200, json=fields)
        return original(path, body)

    hub.write = write  # type: ignore[method-assign]
    _result, log = update(hub, {"labels": ["ci"]}, checked=label_facts(records=records))
    step1 = f"GET /repos/{REPO}/pulls/1105"
    assert hub.reads == ([step1] if records else [step1, step1])
    assert (hub.writes[-1] == DISPATCH) is not records
    assert log == [f"runner.github gate operation_id=op pr=1105 gate={'records' if records else 'dispatched'}\n"]


@pytest.mark.parametrize(
    "checked",
    [
        None,  # an operation without the facts (an older runner's)
        label_facts(),  # the comments decide (`Facts.detail` without `records`)
        label_facts(records=False),
        {"data": {label_ci.DETAIL: "records"}},  # facts of another shape count for nothing
    ],
    ids=["none", "comments", "records-false", "other-shape"],
)
def test_while_the_comments_decide_a_new_ci_starts_the_gate_as_before(checked: dict[str, Any] | None) -> None:
    hub = Hub()
    _result, log = update(hub, {"labels": ["ci"]}, checked=checked)
    assert hub.writes[-1] == DISPATCH
    assert log == ["runner.github gate operation_id=op pr=1105 gate=dispatched\n"]


def present_facts(*, records: bool) -> dict[str, Any]:
    """The operation's checks when the pre-check found `ci` already present (`label_ci._present`): the registration
    names it present, and the facts behind it name whether the records decide (`Facts.detail`)."""
    detail: dict[str, Any] = {"head": HEAD, "reviewed": None, "unwritable": False}
    if records:
        detail |= {"records": True, "unread": None}
    registration = {"requested": True, "present": True, "review1": None}
    return {"data": {label_ci.DATA: registration, label_ci.DETAIL: detail}}


@pytest.mark.parametrize("records", [True, False], ids=["records", "comments"])
def test_a_ci_the_pre_check_saw_and_the_update_does_not_keeps_the_hubs_decision(records: bool) -> None:
    """Review 2 of #2440: the pre-check saw `ci` present, the update's own read does not (the label was removed in
    between): while the records decide no gate is started; while the comments decide the update starts it as before."""
    hub = Hub()  # the update's snapshot: no `ci`
    _result, log = update(hub, {"labels": ["ci"]}, checked=present_facts(records=records))
    assert any(write == DISPATCH for write in hub.writes) is not records
    assert log == [f"runner.github gate operation_id=op pr=1105 gate={'records' if records else 'dispatched'}\n"]


@pytest.mark.parametrize("records", [True, False], ids=["records", "comments"])
def test_while_the_records_decide_the_company_app_asks_no_actions_write(
    monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    """Review 2 of #2440 (hint): the company App's token for the labels of an author with the role read is widened by
    `actions: write` (`app.GATE`) only where the update may start the gate, never while the records decide."""
    hub = Hub(role="pull", labels=("bug",))
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    checked = label_facts(records=True) if records else None
    _result, _log = update(hub, {"labels": ["bug", "ci"]}, checked=checked)
    assert opened == [app.Scope(labeller.LABEL_TYPE, REPO, frozenset() if records else app.GATE)]
    assert any(write[1].endswith("/dispatches") for write in hub.writes) is not records


def test_start_gate_itself_no_longer_asks_the_records() -> None:
    """Review 2 of #2440: `_rest`, the only caller of `start_gate`, decides the records (`records_decided`); the gate
    itself has no second guard, so a direct call sends the dispatch whatever the facts say."""
    hub = Hub()
    log: list[str] = []
    ctx = SimpleNamespace(
        data=label_facts(records=True)["data"],
        operation=SimpleNamespace(id="op"),
        context=SimpleNamespace(log=SimpleNamespace(write=log.append)),
    )

    async def main() -> None:
        async with client_of(hub) as client:
            await pull_update.start_gate(ctx, client, REPO, 1105, hub.pull())  # type: ignore[arg-type]

    asyncio.run(main())
    assert hub.writes == [DISPATCH]
    assert log == ["runner.github gate operation_id=op pr=1105 gate=dispatched\n"]


@pytest.mark.parametrize(("status", "outcome"), [(404, "absent"), (403, "refused:forbidden")])
def test_a_repository_without_the_gate_or_a_refused_dispatch_keeps_the_labels(status: int, outcome: str) -> None:
    hub = Hub()
    hub.refuse[DISPATCH[1]] = status
    result, log = update(hub, {"labels": ["ci"]})
    assert result["labels"] == ["ci"]
    assert log == [f"runner.github gate operation_id=op pr=1105 gate={outcome}\n"]


def test_a_pull_request_without_its_default_branch_dispatches_nothing() -> None:
    hub = Hub()
    original = hub.pull
    hub.pull = lambda: {**original(), "base": {"ref": "develop"}}  # type: ignore[method-assign]
    _result, log = update(hub, {"labels": ["ci"]})
    assert log == []


def test_labels_of_an_author_with_the_role_read_are_written_by_the_company_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub drops the labels of an account with the role read silently and refuses it the gate's dispatch: the
    company App writes both; the author's account keeps every other step."""
    hub = Hub(role="pull", labels=("bug",))
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    result, log = update(hub, {"labels": ["bug", " CI "], "title": "New"})
    assert result["labels"] == ["bug", " CI "]
    assert (
        hub.by
        == [
            ("PATCH", f"/repos/{REPO}/pulls/1105", "t"),
            ("POST", f"/repos/{REPO}/issues/1105/labels", "app"),  # only `ci`, never the whole list
            (*DISPATCH[:2], "app"),
        ]
    )
    assert hub.writes[1] == ("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": [" CI "]})
    # least privilege: `actions` write only for the dispatch of a newly added `ci` (`app.GATE`)
    assert opened == [app.Scope(labeller.LABEL_TYPE, REPO, app.GATE)]
    assert app.wanted(labeller.LABEL_TYPE, app.GATE) == {**app.ON_PULL, "actions": "write"}
    assert log == ["runner.github gate operation_id=op pr=1105 gate=dispatched\n"]


def test_the_company_app_removes_only_ci_for_an_author_with_the_role_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2050 at 008dacc (option a): the App removes each label the request leaves out, one at a time."""
    hub = Hub(role="pull", labels=("bug", "ci", "needs review"))
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    _result, log = update(hub, {"labels": ["Bug"]})  # GitHub matches label names without regard to case
    assert hub.by == [
        ("DELETE", f"/repos/{REPO}/issues/1105/labels/ci", "app"),
        ("DELETE", f"/repos/{REPO}/issues/1105/labels/needs review", "app"),  # sent as `needs%20review`
    ]
    assert hub.labels == ["bug"]
    assert opened == [app.Scope(labeller.LABEL_TYPE, REPO)]  # no `ci` added: no `actions` write
    assert log == []


def test_other_labels_of_an_author_with_the_role_read_are_written_one_by_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2050 at 008dacc (option a): exactly the requested difference, label by label - never a
    replacement of the whole set, and no gate without a new `ci`."""
    hub = Hub(role="pull", labels=("old",))
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    result, log = update(hub, {"labels": ["bug", "docs", "bug"]})
    assert hub.writes == [
        ("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": ["bug"]}),
        ("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": ["docs"]}),
        ("DELETE", f"/repos/{REPO}/issues/1105/labels/old", None),
    ]
    assert {who for _method, _path, who in hub.by} == {"app"}
    assert result["labels"] == ["bug", "docs"]
    assert opened == [app.Scope(labeller.LABEL_TYPE, REPO)]
    assert log == []


def test_an_unchanged_label_set_of_an_author_with_the_role_read_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull", labels=("bug",))
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    _result, log = update(hub, {"labels": ["BUG"]})
    assert hub.by == []
    assert opened == []
    assert log == ["runner.github labels operation_id=op pr=1105 unchanged=true\n"]


def test_a_refused_single_label_names_the_label(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull", labels=("old",))
    hub.refuse_app[f"/repos/{REPO}/issues/1105/labels/old"] = 403
    with_company_app(monkeypatch, hub, [])
    with pytest.raises(OperationFailed) as failed:
        update(hub, {"labels": []})
    assert failed.value.message == (
        "Label old refused by dfx-agent: DELETE /repos/{r}/issues/*/labels/* answered HTTP 403 (forbidden): refused;"
        " already written: nothing; not written: -old."
    )


def test_a_refusal_partway_names_what_was_written_and_writes_ci_last(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2050 at 8c42ac3: the second of three writes is refused - the first stays, the message names it
    and the rest, and `ci` (requested first) was not written, so no `ci` stays without the gate's dispatch and a
    repeat still adds it."""
    hub = Hub(role="pull", labels=("old",))
    hub.refuse_app[f"/repos/{REPO}/issues/1105/labels/old"] = 403
    with_company_app(monkeypatch, hub, [])
    with pytest.raises(OperationFailed) as failed:
        update(hub, {"labels": ["ci", "bug"]})
    assert failed.value.message == (
        "Label old refused by dfx-agent: DELETE /repos/{r}/issues/*/labels/* answered HTTP 403 (forbidden): refused;"
        " already written: +bug; not written: -old, +ci."
    )
    assert hub.writes == [("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": ["bug"]})]
    assert hub.labels == ["old", "bug"]
    # the repeat: `ci` is still missing, so it is added - last - and the gate is dispatched
    del hub.refuse_app[f"/repos/{REPO}/issues/1105/labels/old"]
    hub.writes.clear()
    _result, log = update(hub, {"labels": ["ci", "bug"]})
    assert hub.writes == [
        ("DELETE", f"/repos/{REPO}/issues/1105/labels/old", None),
        ("POST", f"/repos/{REPO}/issues/1105/labels", {"labels": ["ci"]}),
        DISPATCH,
    ]
    assert log == ["runner.github gate operation_id=op pr=1105 gate=dispatched\n"]


def test_a_long_refusal_keeps_the_writes_within_the_contract() -> None:
    error = GitHubError("forbidden", status=403, message="x" * 2000, call="DELETE /repos/{r}/issues/*/labels/*")
    failed = labeller.refused("Label old", "dfx-agent", error, (["+bug"], ["-old", "+ci"]))
    assert isinstance(failed, OperationFailed)
    assert failed.message is not None
    assert len(failed.message) <= ops.REFUSED_MAX
    assert failed.message.endswith("...; already written: +bug; not written: -old, +ci.")


def test_labels_of_an_author_who_may_label_stay_with_the_author(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="triage")
    opened: list[app.Scope] = []
    with_company_app(monkeypatch, hub, opened)
    update(hub, {"labels": ["ci"]})
    assert hub.by == [("PATCH", f"/repos/{REPO}/issues/1105", "t"), (*DISPATCH[:2], "t")]
    assert opened == []


def test_a_refused_ci_names_the_step_the_writer_and_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(role="pull")
    hub.refuse_app[f"/repos/{REPO}/issues/1105/labels"] = 403
    with_company_app(monkeypatch, hub, [])
    with pytest.raises(OperationFailed) as failed:
        update(hub, {"labels": ["ci"]})
    assert failed.value.message == (
        "Label ci refused by dfx-agent: POST /repos/{r}/issues/*/labels answered HTTP 403 (forbidden): refused;"
        " already written: nothing; not written: +ci."
    )


def test_another_organizations_app_never_writes_the_labels_of_an_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2050 at a1e7d3d: `github.update_pull_request` of an author with the role read never borrows another
    organization's App (and its `actions` write for a new `ci`); it fails visibly and writes nothing."""
    hub = Hub(role="pull", labels=("old",))
    device_apps(monkeypatch, [(FOREIGN_APP, OTHER_ORG)])
    with pytest.raises(OperationFailed) as failed:
        update(hub, {"labels": ["bug", "ci"]})
    assert failed.value.message == (
        "Labels: the company App must write them, and there is no company App for octo-org on this device"
        f" ({labeller.NOT_THIS_ORGANIZATION}); nothing was changed in {REPO}."
    )
    assert hub.writes == []


def test_ci_of_an_author_with_the_role_read_without_the_app_fails_visibly() -> None:
    hub = Hub(role="pull")
    with pytest.raises(OperationFailed) as failed:
        update(hub, {"labels": ["ci"]})
    assert failed.value.message is not None
    assert failed.value.message.startswith("Labels: the company App must write them, and there is no company App")
    assert hub.writes == []


def test_labels_with_ci_ask_the_app_for_actions_write() -> None:
    assert app.writes_of("github.update_pull_request", {"labels": ["CI"]}) == app.GATE
    assert app.writes_of("github.update_pull_request", {"labels": ["ci"], "draft": True}) == app.GATE | app.DRAFT
    assert app.writes_of("github.update_pull_request", {"labels": ["bug"]}) == frozenset()
    # `draft` false is the hub's Ready (WP-29b, ADR-1939): the device writes nothing for it
    assert app.writes_of("github.update_pull_request", {"draft": True}) == app.DRAFT
    assert app.writes_of("github.update_pull_request", {"draft": False}) == frozenset()
    assert app.writes_of("github.comment", {"labels": ["ci"]}) == frozenset()
