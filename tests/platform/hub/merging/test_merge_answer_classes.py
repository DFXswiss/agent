"""Review 2 of #4187 at 0e71c55e, findings 2 and 3: one function classes every answer of GitHub to the merge call
(`merge_class`) and one every answer to the enqueue mutation (`enqueue_class`), before any other branch. Merged only
with `200`, `merged` true and a valid SHA; the refusal for the missing permission `workflows` only when it is the whole
answer without a sign of a merge; everything else unclear, which never leads to a write more or a recorded result.
Each combination of the tables has exactly one expected class, and the writer acts on that class alone."""

from __future__ import annotations

import itertools
import json
from typing import Any

import httpx
import pytest

from agent_hub.merging.github_writer import (
    ENQUEUED_CLASS,
    LACKING,
    MERGED,
    QUEUED,
    REFUSAL,
    UNCLEAR,
    WORKFLOWS,
    enqueue_class,
    merge_class,
)
from agent_hub.merging.policy import WORKFLOWS_REFUSED
from tests.platform.hub.merging.test_github_writer import (
    MERGE,
    REQUEST,
    GitHub,
    Tokens,
    enqueues,
    pull,
    reads,
    writer,
)

VALID = "c" * 40
MISSING = object()
"""A field the answer does not carry."""
WORDS = "refusing to allow a GitHub App to create or update workflow `{}` without `workflows` permission"
REFUSAL_TEXT = WORDS.format(".github/workflows/ci.yml")
QUEUE_FILE = WORDS.format(".github/workflows/merge queue.yml")
"""The whole refusal for `workflows` of a file whose name carries the words of the merge queue."""
QUEUE_TEXT = "Pull request must be merged through the merge queue."
BOTH = f"{REFUSAL_TEXT}. {QUEUE_TEXT}"
OTHER = "Pull Request successfully merged"
MESSAGES = {"refusal": REFUSAL_TEXT, "queue_file": QUEUE_FILE, "queue": QUEUE_TEXT, "both": BOTH, "other": OTHER}
STATUSES = (200, 201, 403, 404, 405, 409, 422, 500, 502)
MERGED_VALUES: dict[str, Any] = {"true": True, "false": False, "missing": MISSING, "zero": 0, "empty": "", "null": None}
"""`merged` as GitHub may send it: only the literal false, null or absent says no merge; `0` and `""` equal nothing
false here, though Python's equality would take `0` for false (Review 2 of #4187 at 515e2272)."""
NO_MERGE = ("false", "missing", "null")
SHAS: dict[str, Any] = {"valid": VALID, "invalid": "not-a-sha", "missing": MISSING}


def expected(status: int, merged: str, sha: str, message: str) -> str:
    """The one class of each combination, as the order states it."""
    if status == 200:
        whole = merged == "true" and sha == "valid" and message == "other"
        return MERGED if whole else UNCLEAR
    if status not in (403, 404, 405, 409, 422):
        return UNCLEAR
    if merged not in NO_MERGE or sha == "valid":  # a sign of a merge beside a refusal: contradictory
        return UNCLEAR
    if message in ("refusal", "queue_file"):
        return LACKING
    if status == 405 and message == "queue":
        return QUEUED
    return REFUSAL


def body(merged: str, sha: str, message: str) -> dict[str, Any]:
    found: dict[str, Any] = {"message": MESSAGES[message]}
    if MERGED_VALUES[merged] is not MISSING:
        found["merged"] = MERGED_VALUES[merged]
    if SHAS[sha] is not MISSING:
        found["sha"] = SHAS[sha]
    return found


TABLE = [
    (status, merged, sha, message, expected(status, merged, sha, message))
    for status, merged, sha, message in itertools.product(STATUSES, MERGED_VALUES, SHAS, MESSAGES)
]


@pytest.mark.parametrize(("status", "merged", "sha", "message", "kind"), TABLE)
def test_every_merge_answer_has_one_class(status: int, merged: str, sha: str, message: str, kind: str) -> None:
    """Red at 0e71c55e: a `200` with `merged` false and a valid SHA was a merge, and a `405` naming the merge queue
    went to the enqueue before a sign of a merge was looked at. Red at 515e2272: a refusal with `merged: 0` was a
    refusal, as `0` equals false in Python (`_merge_signs`)."""
    classed = merge_class(status, body(merged, sha, message))
    assert classed.kind == kind
    if kind == MERGED:
        assert classed.code == VALID


@pytest.mark.parametrize(("status", "merged", "sha", "message", "kind"), TABLE)
def test_the_writer_acts_on_the_class_alone(status: int, merged: str, sha: str, message: str, kind: str) -> None:
    """Through the writer, for a head the kept facts say changes no workflow file (a write with `merge`): merged
    records the SHA, the refusal for `workflows` leads to exactly one write more with `merge.workflows`, the queue's
    refusal to the read and the enqueue, another refusal to `refused`, and unclear to nothing more - one call, no
    write with `merge.workflows`, no enqueue."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(status, json=body(merged, sha, message)))
    entry = {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}
    github.on("POST", "/graphql", httpx.Response(200, json=pull()), httpx.Response(200, json=entry))
    found = writer(github, tokens).merge(REQUEST, "squash")
    wider = [scope for _repo, scope in tokens.asked if scope == dict(WORKFLOWS)]
    puts = [sent for sent in github.seen if sent.method == "PUT"]
    if kind == MERGED:
        assert (found.outcome, found.merge_sha, len(github.seen)) == ("merged", VALID, 1)
    elif kind == LACKING:
        assert (len(puts), len(wider)) == (2, 1)  # the second answer is the same refusal: ended by name
        assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    elif kind == QUEUED:
        assert (found.outcome, len(enqueues(github)), reads(github)) == ("enqueued", 1, 1)
    elif kind == REFUSAL:
        assert (found.outcome, found.code, len(github.seen)) == ("refused", f"http_{status}", 1)
    else:
        assert (found.outcome, len(github.seen), wider) == ("unclear", 1, [])
    assert [json.loads(put.content)["sha"] for put in puts] == [REQUEST.head_sha] * len(puts)


def test_the_rate_limit_and_a_moved_base_are_unclear_before_any_refusal() -> None:
    for message in MESSAGES.values():  # whatever the words: GitHub's rate limit refuses nothing about the merge
        assert merge_class(403, {"message": message}, rate_limited=True) == (UNCLEAR, "rate_limited")
    moved = "Base branch was modified. Review and try again."
    assert merge_class(405, {"message": moved}) == (UNCLEAR, "base_moved")
    assert merge_class(409, {"message": moved}) == (UNCLEAR, "base_moved")
    assert merge_class(405, {"message": moved, "merged": True}) == (UNCLEAR, "contradictory_answer")
    assert merge_class(422, {"message": {"text": REFUSAL_TEXT}}) == (REFUSAL, "http_422")  # no string: no text


ENTRY = {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}
DATA: dict[str, Any] = {
    "absent": MISSING,
    "null": None,
    "field_null": {"enqueuePullRequest": None},
    "entry": ENTRY,
    "entry_null": {"enqueuePullRequest": {"mergeQueueEntry": None}},
    "entry_empty_id": {"enqueuePullRequest": {"mergeQueueEntry": {"id": ""}}},
    "malformed": {"enqueuePullRequest": {}},
    "other_field": {"enqueuePullRequest": None, "other": {"id": "x"}},
}
REFUSAL_ITEM = {"type": "FORBIDDEN", "path": ["enqueuePullRequest"], "message": REFUSAL_TEXT}
OTHER_ITEM = {"type": "UNPROCESSABLE", "message": "Pull request is in clean status"}
ERRORS: dict[str, Any] = {
    "absent": MISSING,
    "null": None,
    "empty": [],
    "refusal": [REFUSAL_ITEM],
    "graphql_refusal": [{**REFUSAL_ITEM, "message": f"Pull request {REFUSAL_TEXT}"}],
    "queue_file_refusal": [{**REFUSAL_ITEM, "message": QUEUE_FILE}],
    "other": [OTHER_ITEM],
    "refusal_and_other": [REFUSAL_ITEM, OTHER_ITEM],
    "not_a_list": REFUSAL_TEXT,
}


def enqueue_expected(data: str, errors: str) -> str:
    """The one class of each enqueue answer, as the order states it."""
    if errors in ("absent", "null", "empty"):
        return ENQUEUED_CLASS if data == "entry" else UNCLEAR
    if errors in ("refusal", "graphql_refusal", "queue_file_refusal") and data in ("absent", "null", "field_null"):
        return LACKING
    return UNCLEAR


def answer(data: str, errors: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    if DATA[data] is not MISSING:
        found["data"] = DATA[data]
    if ERRORS[errors] is not MISSING:
        found["errors"] = ERRORS[errors]
    return found


ENQUEUE_TABLE = [(data, errors, enqueue_expected(data, errors)) for data, errors in itertools.product(DATA, ERRORS)]


@pytest.mark.parametrize(("data", "errors", "kind"), ENQUEUE_TABLE)
def test_every_enqueue_answer_has_one_class(data: str, errors: str, kind: str) -> None:
    """Red at 0e71c55e: an answer without errors was enqueued whatever its data said."""
    assert enqueue_class(answer(data, errors)) == kind


@pytest.mark.parametrize(("data", "errors", "kind"), ENQUEUE_TABLE)
def test_an_unclear_enqueue_answer_is_read_and_never_written_again(data: str, errors: str, kind: str) -> None:
    """Through the writer: enqueued at once only for the class `enqueued`; the refusal for `workflows` leads to
    exactly one enqueue more; every unclear answer to one read of the pull request and no second enqueue - `enqueued`
    when the read shows the entry, `queue_refused` when it shows none, which the executor records only once the hub's
    own facts show the pull request not merged (`test_executor_workflows.py`, KONZEPT E-93)."""
    for shown in (True, False):
        github, tokens = GitHub(), Tokens()
        github.on("PUT", MERGE, httpx.Response(405, json={"message": QUEUE_TEXT}))
        settled = pull("MQE_1") if shown else pull()
        later = {"data": ENTRY} if kind == LACKING else settled
        sequence = (pull(), answer(data, errors), later)
        github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in sequence))
        found = writer(github, tokens).merge(REQUEST, "squash")
        if kind == ENQUEUED_CLASS:
            assert (found.outcome, len(enqueues(github)), reads(github)) == ("enqueued", 1, 1)
        elif kind == LACKING:
            assert (found.outcome, len(enqueues(github)), reads(github)) == ("enqueued", 2, 1)
        else:
            assert (len(enqueues(github)), reads(github)) == (1, 2)
            assert (found.outcome, found.code) == (("enqueued", None) if shown else ("refused", "queue_refused"))
            assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]
