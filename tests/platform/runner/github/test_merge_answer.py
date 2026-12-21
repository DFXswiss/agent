"""U-RUN-github (ADR-1905): the registration names a `github.merge`'s pull request and head only towards a hub that
takes them, the decision carries the hub's merge request to the executor, the executor returns it in the form of
`result_github_merge_requested`, and a guest of an older golden gets it as a failed answer that names the request."""

from __future__ import annotations

from typing import Any

from agent_runner.github import merge_answer, merge_release
from agent_runner.operations import register
from agent_runner.subagents import guest_features

from ..operations.kit import REQUEST_ID, hub_request

TARGET = {"repo": "DFXswiss/agent", "number": 1893, "head_sha": "a" * 40}


def test_only_a_hub_of_limits_api_8_takes_the_target() -> None:
    for desired in (
        None,
        {},
        {"limits": 3},
        {"limits": {"api": 7}},
        {"limits": {"api": "8"}},
        {"limits": {"api": True}},
    ):
        assert merge_release.hub_takes_target(desired) is False, desired
    assert merge_release.hub_takes_target({"limits": {"api": 8}}) is True
    assert merge_release.target_of({"repo": "DFXswiss/agent", "number": 1893, "head_sha": "A" * 40}) == TARGET


def test_the_decision_carries_the_hub_s_merge_request() -> None:
    answer = {"merge_request": hub_request(TARGET, "key-1")}
    decision = register.parse_decision({"state": "accepted", "merge_request": answer})
    assert decision.merge_request == answer
    assert register.parse_decision({"state": "accepted"}).merge_request is None
    for broken in ("x", ["x"]):
        try:
            register.parse_decision({"state": "accepted", "merge_request": broken})
        except ValueError:
            continue
        raise AssertionError(broken)


def test_the_result_of_a_request() -> None:
    request = {**hub_request(TARGET, "key-1", state="merged"), "merge_sha": "c" * 40, "reason": None}
    assert merge_answer.result_of(request) == {
        "requested": True,
        "request_id": REQUEST_ID,
        "number": 1893,
        "base": "develop",
        "head_sha": "a" * 40,
        "state": "merged",
        "reason": None,
        "merge_sha": "c" * 40,
    }


def older(answer: dict[str, Any]) -> dict[str, Any]:
    return guest_features.without_merge_request(answer)


def test_an_older_guest_reads_the_request_as_a_failure_that_names_it() -> None:
    result = merge_answer.result_of(hub_request(TARGET, "key-1"))
    found = older({"operation_id": "op", "status": "succeeded", "result": result})
    assert found["status"] == "failed"
    assert found["error"]["code"] == "upstream_error"
    assert REQUEST_ID in found["error"]["message"]
    assert "github.get_pull_request" in found["error"]["message"]
    other = {"operation_id": "op", "status": "succeeded", "result": {"merged": True}}
    assert older(other) == other
    assert older({"operation_id": "op", "status": "pending"}) == {"operation_id": "op", "status": "pending"}
    assert guest_features.MERGE_REQUESTS in [feature for feature, _form in guest_features.older_forms("github.merge")]
