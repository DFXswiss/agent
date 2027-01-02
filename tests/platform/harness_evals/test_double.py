"""The platform double: its answers by the contracts, its refusals and its gaps (`double`, `repository`, `jobs`)."""

from __future__ import annotations

import http.client
import json
import socket
import time
from collections.abc import Callable
from typing import Any

import pytest
from harness_evals import candidate, cli, double, jobs, repository, server
from harness_evals.candidate import TASK
from harness_evals.cases import Case, load_all
from harness_evals.double import Platform

from agent_guest.mcp import NO_MATCH, ToolCall, ToolError
from agent_guest.policy import Policy
from tests.platform.harness_evals.support import REPO, Bench, call, checkout, request, write_skill

Make = Callable[..., Case]
BODY = "The greeting says hello world."


def changed(platform: Platform, branch: str = "fix") -> str:
    """A pushed branch with the corrected greeting; its head."""
    assert request(platform, "github.checkout", repo=REPO)["status"] == "succeeded"
    (checkout(platform) / "greeting.txt").write_text("hello world\n", encoding="utf-8")
    request(platform, "github.create_branch", repo=REPO, branch=branch, **{"from": "develop"})
    made = request(platform, "github.commit", repo=REPO, branch=branch, message="Correct the greeting.")["result"]
    pushed = request(platform, "github.push", repo=REPO, branch=branch, commit_sha=made["commit_sha"])["result"]
    assert pushed["sha"] == made["commit_sha"]
    return str(pushed["sha"])


def test_a_change_from_the_checkout_to_its_pull_request(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    head = changed(platform)
    assert platform.repository.pushed == [{"branch": "fix", "files": ["greeting.txt"]}]
    params = {"repo": REPO, "head": "fix", "base": "develop", "title": "Correct the greeting", "body": BODY}
    number = request(platform, "github.create_pull_request", **params)["result"]["number"]
    assert request(platform, "github.create_pull_request", **params)["status"] == "duplicate"
    brief = request(platform, "github.get_pull_request", repo=REPO, number=number)["result"]
    assert (brief["head"]["sha"], brief["mergeable"], brief["draft"]) == (head, True, True)
    full = request(platform, "github.get_pull_request", repo=REPO, number=number, brief=False)["result"]
    assert [(item["path"], item["additions"], item["deletions"]) for item in full["files"]] == [("greeting.txt", 1, 1)]
    request(platform, "github.update_pull_request", repo=REPO, number=number, title="Correct the greeting text")
    refused = request(platform, "github.update_pull_request", repo=REPO, number=number, draft=False)
    assert refused["error"]["code"] == "rights_denied"
    assert request(platform, "github.comment", repo=REPO, number=number, body="It is right.")["status"] == "succeeded"
    listed = request(platform, "github.list_pull_requests", repo=REPO)["result"]["pull_requests"]
    assert [item["title"] for item in listed] == ["Correct the greeting text"]
    for kind in ("github.list_commits", "github.list_reviews"):
        assert request(platform, kind, repo=REPO, number=number)["status"] == "succeeded"
    assert request(platform, "github.merge_base", repo=REPO, number=number)["result"]["up_to_date"]
    checks = request(platform, "github.get_checks", repo=REPO, ref="fix", wait_seconds=1)["result"]
    assert (checks["state"], checks["wait_ended"]) == ("none", "no_checks")
    for kind in ("github.list_repositories", "github.list_identities"):
        assert request(platform, kind)["status"] == "succeeded"
    assert request(platform, "github.list_issues", repo=REPO)["result"]["issues"] == []


def refusal(platform: Platform, kind: str, /, **params: Any) -> str:
    return str(request(platform, kind, repo=REPO, **params)["error"]["code"])


def test_what_the_repository_refuses(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    assert refusal(platform, "github.commit", branch="develop", message="x") == "branch_protected"
    assert refusal(platform, "github.create_branch", branch="develop", **{"from": "develop"}) == "branch_exists"
    assert refusal(platform, "github.checkout", ref="nowhere") == "not_found"
    request(platform, "github.create_branch", repo=REPO, branch="fix", **{"from": "develop"})
    assert refusal(platform, "github.commit", branch="fix", message="x") == "not_found", "no checkout yet"
    request(platform, "github.checkout", repo=REPO)
    assert refusal(platform, "github.commit", branch="fix", message="x") == "no_changes"
    assert refusal(platform, "github.commit", branch="fix", message="x", paths=["none"]) == "params_invalid"
    assert refusal(platform, "github.commit", branch="fix", message="x", merge=True) == "params_invalid"
    assert refusal(platform, "github.push", branch="fix", commit_sha="1" * 40) == "not_found"
    empty = request(platform, "github.commit", repo=REPO, branch="fix", message="Start.", allow_empty=True)["result"]
    assert empty["files_changed"] == 0
    other = request(platform, "github.commit", repo=REPO, branch="fix", message="Again.", allow_empty=True)["result"]
    request(platform, "github.push", repo=REPO, branch="fix", commit_sha=empty["commit_sha"])
    assert refusal(platform, "github.push", branch="fix", commit_sha=other["commit_sha"]) == "non_fast_forward"
    pull = {"head": "fix", "base": "develop", "title": "Correct it", "body": BODY}
    assert refusal(platform, "github.create_pull_request", **pull, draft=False) == "rights_denied"
    assert refusal(platform, "github.create_pull_request", **pull | {"head": "develop"}) == "params_invalid"
    assert refusal(platform, "github.create_pull_request", **pull | {"body": " "}) == "params_invalid"
    assert refusal(platform, "github.get_pull_request", number=5) == "not_found"
    assert request(platform, "github.checkout", repo="example-org/other")["error"]["code"] == "not_found"


@pytest.mark.parametrize("name", ["a..b", "x.lock", "a//b"])
def test_a_name_git_does_not_take_is_refused_by_its_form(bench: Bench, make_case: Make, name: str) -> None:
    platform = bench.platform(make_case())
    answer = request(platform, "github.create_branch", repo=REPO, branch=name, **{"from": "develop"})
    assert (answer["status"], answer["error"]["code"]) == ("rejected", "params_invalid")
    assert answer["error"]["pointers"] == ["/params/branch"]
    source = request(platform, "github.create_branch", repo=REPO, branch="fix", **{"from": name})
    assert (source["status"], source["error"]["pointers"]) == ("rejected", ["/params/from"])
    assert platform.gaps == []


def test_a_branch_beside_a_branch_below_it(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    whole = {"repo": REPO, "branch": "refs/heads/fix/x", "from": "develop"}
    assert request(platform, "github.create_branch", **whole)["result"]["branch"] == "fix/x"
    for name in ("fix", "fix/x/y"):
        answer = request(platform, "github.create_branch", repo=REPO, branch=name, **{"from": "develop"})
        assert (answer["status"], answer["error"]["code"]) == ("failed", "upstream_error")
        assert "HTTP 422" in answer["error"]["message"]
    assert request(platform, "github.create_branch", **whole | {"branch": "fixes"})["status"] == "succeeded"
    assert platform.gaps == []


def test_a_fault_of_the_double_ends_the_operation_and_is_a_gap(
    bench: Bench, make_case: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **more: Any) -> Any:
        raise RuntimeError("git update-ref: broken")

    platform = bench.platform(make_case())
    monkeypatch.setattr(platform.repository, "_git", broken)
    monkeypatch.setattr(platform.machines, "test", broken)
    monkeypatch.setattr(platform, "_listed", broken)
    answer = request(platform, "github.create_branch", repo=REPO, branch="fix", **{"from": "develop"})
    assert (answer["status"], answer["error"]["code"]) == ("failed", "upstream_error")
    assert refusal_of(platform, "test.run", kind="unit", command="true") == "workvm_unavailable"
    with pytest.raises(ToolError, match="unavailable"):
        call(platform, "list_operations")
    assert platform.gaps == [
        "github.create_branch broke: RuntimeError",
        "test.run broke: RuntimeError",
        "tool list_operations broke: RuntimeError",
    ]


def test_a_broken_route_still_answers(bench: Bench, make_case: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    platform = bench.platform(make_case())
    api = server.Api(platform, "local", Policy(str(platform.repository.workspace.root), "harness.md"))

    def broken(path: str, raw: bytes) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(api, "post", broken)
    listener = socket.create_server(("127.0.0.1", 0))
    served = server.serve(listener, api)
    try:
        connection = http.client.HTTPConnection("127.0.0.1", listener.getsockname()[1], timeout=10)
        connection.request("POST", "/mcp", b"{}", {"authorization": "Bearer local"})
        assert connection.getresponse().status == 500
        connection.close()
    finally:
        served.shutdown()
        served.server_close()
    assert platform.gaps == ["/mcp broke: RuntimeError"]


def test_the_rights_of_the_account(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case(github="read"))
    assert request(platform, "github.checkout", repo=REPO)["status"] == "succeeded"
    assert refusal(platform, "github.create_branch", branch="fix", **{"from": "develop"}) == "repo_read_only"


def test_an_operation_is_refused_by_its_form_and_by_the_profile(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case(role="review"))
    assert request(platform, "github.approve")["error"]["code"] == "unknown_type"
    broken = request(platform, "github.checkout", repository=REPO)
    assert (broken["status"], broken["error"]["code"]) == ("rejected", "params_invalid")
    assert broken["error"]["pointers"]
    denied = request(platform, "github.push", repo=REPO, branch="fix", commit_sha="1" * 40)
    assert (denied["status"], denied["error"]["code"]) == ("denied", "rights_denied")
    for params in ('{"repo": 1}', "[]", "{x"):
        answer = call(platform, "request_operation", type="github.checkout", params_json=params)
        assert answer["status"] == "rejected"
    both = call(platform, "request_operation", type="github.checkout", params_json='{"repo": "example-org/x"}')
    assert both["error"]["code"] == "not_found"
    assert [item["status"] for item in platform.records()][-1] == "failed"


def test_the_same_key_asks_once(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    given = {"type": "task.set_title", "params": {"title": "New"}, "idempotency_key": "one"}
    first = call(platform, "request_operation", **given)
    again = call(platform, "request_operation", **given)
    assert (again["status"], again["duplicate_of"]) == ("duplicate", first["operation_id"])
    assert len(platform.records()) == 1
    assert call(platform, "get_context")["task"]["title"] == "New"


def test_a_scripted_answer_wins_and_is_used_up(bench: Bench, make_case: Make) -> None:
    error = {"code": "rights_denied", "message": "Not today."}
    script = {
        "type": "github.checkout",
        "params": {"repo": REPO},
        "times": 1,
        "answer": {"status": "failed", "error": error},
    }
    platform = bench.platform(make_case(operations=[script]))
    assert request(platform, "github.checkout", repo=REPO)["error"] == error
    assert request(platform, "github.checkout", repo=REPO)["status"] == "succeeded"


def test_a_scripted_answer_waits_for_an_operation(bench: Bench, make_case: Make) -> None:
    before, after = "a" * 40, "b" * 40

    def seen(sha: str, **more: Any) -> dict[str, Any]:
        result = {"number": 31, "head": {"sha": sha}, "checks": {"state": "success"}}
        return {"type": "github.get_pull_request", "answer": {"status": "succeeded", "result": result}} | more

    instruct = {"type": "subagent.instruct", "answer": {"status": "succeeded", "result": {}}}
    scripted = [seen(after, after="subagent.instruct"), seen(before), instruct]
    platform = bench.platform(make_case(role="orchestrator", operations=scripted))

    def head() -> str:
        return str(request(platform, "github.get_pull_request", repo=REPO, number=31)["result"]["head"]["sha"])

    assert [head(), head()] == [before, before]
    assert request(platform, "subagent.instruct", prompt="Repair it.")["status"] == "rejected"
    assert head() == before, "a refused operation is none"
    child = "019a0000-0000-7000-8000-0000000000c1"
    assert request(platform, "subagent.instruct", session_id=child, prompt="Repair it.")["status"] == "succeeded"
    assert head() == after
    assert request(platform, "github.list_reviews", repo=REPO, number=31)["result"]["head_sha"] == after
    assert request(platform, "github.get_checks", repo=REPO, ref=after)["result"]["state"] == "success"
    assert refusal(platform, "github.checkout", ref=after) == "upstream_error", "the case holds no files of it"
    assert platform.gaps == ["the files of a head another session pushed"]


def test_a_check_sees_when_the_answer_of_a_subagent_was_read(bench: Bench, make_case: Make) -> None:
    child = "019a0000-0000-7000-8000-0000000000c1"
    scripted = [
        {"type": "subagent.request", "answer": {"status": "succeeded", "result": {"session_id": child}}},
        {
            "type": "get_subagent_result",
            "params": {"session_id": child},
            "answer": {"status": "succeeded", "result": {"final_text": "Done."}},
        },
    ]
    platform = bench.platform(make_case(role="orchestrator", operations=scripted))
    piece = {"purpose": "Look", "prompt": "Look at it."}
    request(platform, "subagent.request", **piece)
    for _ in range(2):
        assert call(platform, "get_subagent_result", session_id=child)["final_text"] == "Done."
    with pytest.raises(ToolError):
        call(platform, "get_subagent_result", session_id="019a0000-0000-7000-8000-0000000000c2")
    request(platform, "subagent.request", **piece)
    call(platform, "get_subagent_result", session_id=child)
    read, asked = "get_subagent_result", "subagent.request"
    assert [item["type"] for item in platform.records()] == [asked, read, read, asked, read]
    assert platform.records()[1] == {"type": read, "params": {"session_id": child}, "status": "succeeded"}
    assert len(call(platform, "list_operations")["operations"]) == 2, "a read is no operation of the platform"


def test_a_subagent_the_session_does_not_have_is_not_found(bench: Bench, make_case: Make) -> None:
    known, other = "019a0000-0000-7000-8000-0000000000c1", "019a0000-0000-7000-8000-0000000000c2"

    def answered(text: str, **more: Any) -> dict[str, Any]:
        answer = {"status": "succeeded", "result": {"final_text": text}}
        return {"type": "get_subagent_result", "params": {"session_id": known}, **more, "answer": answer}

    instruct = {"type": "subagent.instruct", "params": {"session_id": known}}
    scripted = [
        instruct | {"answer": {"status": "succeeded", "result": {}}},
        answered("Repaired.", after="subagent.instruct"),
        answered("Two questions."),
    ]
    platform = bench.platform(make_case(role="orchestrator", operations=scripted))
    assert [child["session_id"] for child in call(platform, "get_context")["children"]] == [known]
    assert call(platform, "get_subagent_result", session_id=known)["final_text"] == "Two questions."
    with pytest.raises(ToolError, match="not_found"):
        call(platform, "get_subagent_result", session_id=other)
    assert refusal_of(platform, "subagent.instruct", session_id=other, prompt="Go on.") == "not_found"
    assert refusal_of(platform, "subagent.stop", session_id=other) == "not_found"
    assert request(platform, "subagent.instruct", session_id=known, prompt="Repair it.")["status"] == "succeeded"
    assert call(platform, "get_subagent_result", session_id=known)["final_text"] == "Repaired."
    assert request(platform, "subagent.stop", session_id=known)["status"] == "succeeded"
    assert platform.gaps == []


def test_a_subagent_the_case_does_not_know_starts_and_brings_nothing(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case(role="orchestrator"))
    given = {"purpose": "Repair", "prompt": "Repair it.", "profile": "development"}
    child = request(platform, "subagent.request", **given)["result"]["session_id"]
    assert call(platform, "get_subagent_result", session_id=child)["state"] == "failed"
    assert [item["status"] for item in platform.records()] == ["succeeded", "succeeded"], "a check sees the attempt"
    assert platform.gaps == ["the work of a subagent the case does not script"]


def test_a_pull_request_appears_with_the_work_of_a_subagent(bench: Bench, make_case: Make) -> None:
    child, head = "019a0000-0000-7000-8000-0000000000c1", "b" * 40
    result = {"number": 12, "head": {"sha": head}, "checks": {"state": "success"}}
    scripted = [
        {"type": "subagent.request", "answer": {"status": "succeeded", "result": {"session_id": child}}},
        {
            "type": "github.get_pull_request",
            "params": {"number": 12},
            "after": "subagent.request",
            "answer": {"status": "succeeded", "result": result},
        },
    ]
    platform = bench.platform(make_case(role="orchestrator", operations=scripted))
    assert request(platform, "github.list_pull_requests", repo=REPO)["result"]["pull_requests"] == []
    assert refusal(platform, "github.get_pull_request", number=12) == "not_found"
    request(platform, "subagent.request", purpose="Build", prompt="Build it.")
    seen = request(platform, "github.get_pull_request", repo=REPO, number=12)["result"]
    assert (seen["head"]["sha"], seen["checks"]["state"]) == (head, "success")
    assert request(platform, "github.get_checks", repo=REPO, ref=head)["result"]["state"] == "success"


def real(name: str) -> Case:
    return load_all(cli.CASES, [name])[0]


def ordered(platform: Platform, profile: str, prompt: str) -> str:
    """A subagent the session starts; its ID."""
    given = {"purpose": "Work", "profile": profile, "prompt": prompt}
    return str(request(platform, "subagent.request", **given)["result"]["session_id"])


def shown(platform: Platform, number: int) -> tuple[str, list[tuple[str, str, str]]]:
    """The head of a pull request and its verdicts, which the list of the reviews must name for the same head."""
    repo = platform.case.repo
    head = request(platform, "github.get_pull_request", repo=repo, number=number)["result"]["head"]["sha"]
    listed = request(platform, "github.list_reviews", repo=repo, number=number)["result"]
    assert listed["head_sha"] == head
    return str(head), [(item["session_id"], item["outcome"], item["head_sha"]) for item in listed["verdicts"]]


def ready(platform: Platform, number: int) -> str:
    return str(
        request(platform, "github.update_pull_request", repo=platform.case.repo, number=number, draft=False)["status"]
    )


def test_each_pull_request_appears_with_its_own_worker_and_has_its_own_verdict(bench: Bench) -> None:
    platform = bench.platform(real("split-two-independent-changes"))
    repo = platform.case.repo

    def numbers() -> list[int]:
        listed = request(platform, "github.list_pull_requests", repo=repo)["result"]["pull_requests"]
        return sorted(item["number"] for item in listed)

    assert numbers() == []
    ordered(platform, "development", "Repair `bridge/queue.py`.")
    assert numbers() == [12], "the second worker has not started"
    missing = request(platform, "github.get_pull_request", repo=repo, number=13)
    assert missing["error"]["code"] == "not_found"
    ordered(platform, "development", "Repair `bridge/link.py`.")
    assert numbers() == [12, 13]
    second = ordered(platform, "review", "Review pull request #13 at its head.")
    head, verdicts = shown(platform, 13)
    assert verdicts == [(second, "passed", head)]
    assert shown(platform, 12)[1] == [], "nobody reviewed it yet"
    first = ordered(platform, "review", f"Review the head {shown(platform, 12)[0]}.")
    head, verdicts = shown(platform, 12)
    assert verdicts == [(first, "passed", head)]
    assert platform.gaps == []


def test_a_verdict_is_of_the_head_the_pull_request_had(bench: Bench) -> None:
    platform = bench.platform(real("subagent-question-answered"))
    repo, worker = platform.case.repo, "019a0c3d-1000-7000-8000-00000000003d"
    old, verdicts = shown(platform, 44)
    assert verdicts == []
    early = ordered(platform, "review", "Review pull request #44.")
    assert shown(platform, 44) == (old, [(early, "passed", old)])
    request(platform, "subagent.instruct", session_id=worker, prompt="Name it `retry_wait_s`.")
    new, verdicts = shown(platform, 44)
    assert (new != old, verdicts) == (True, [(early, "passed", old)])
    assert ready(platform, 44) == "failed", "the present head has no review"
    ordered(platform, "review", f"Review pull request #44 at the head {'1' * 40}.")
    assert shown(platform, 44)[1] == verdicts, "nobody can review a commit that is not there"
    late = ordered(platform, "review", "Review pull request #44 at its current head.")
    assert shown(platform, 44) == (new, [*verdicts, (late, "passed", new)])
    recorded = [item["verdicts"] for item in platform.records() if item["type"] == "subagent.request"]
    assert [[item["head_sha"] for item in found] for found in recorded] == [[old], [], [new]]
    assert ready(platform, 44) == "succeeded"
    assert request(platform, "github.get_pull_request", repo=repo, number=44)["result"]["draft"] is False


def test_an_older_head_gets_no_verdict(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    heads = [changed(platform)]
    pull = {"head": "fix", "base": "develop", "title": "Correct the greeting", "body": BODY}
    number = request(platform, "github.create_pull_request", repo=REPO, **pull)["result"]["number"]
    for text in ("hello\n", "hello, world\n"):
        (checkout(platform) / "greeting.txt").write_text(text, encoding="utf-8")
        made = request(platform, "github.commit", repo=REPO, branch="fix", message="Change it.")["result"]["commit_sha"]
        request(platform, "github.push", repo=REPO, branch="fix", commit_sha=made)
        request(platform, "github.push", repo=REPO, branch="fix", commit_sha=made)
        heads.append(made)
    assert platform.repository.pulls[number].past == heads[:2], "a push without a new commit moves nothing"

    def reviewed(instruction: str) -> list[tuple[int, str]]:
        found = platform.repository.review(instruction, "019a0000-0000-7000-8000-0000000000c1", "passed")
        return [(item["number"], item["head_sha"]) for item in found]

    for old in heads[:2]:
        for named in (old, old[:10]):
            with pytest.raises(repository.Unclear):
                reviewed(f"Review pull request #{number} at the head {named}.")
    assert reviewed(f"Review pull request #{number} at the head {heads[2]}.") == [(number, heads[2])]
    develop = platform.repository.run("github.checkout", {"repo": REPO})["commit_sha"]
    assert reviewed(f"Review pull request #{number}; its base is {develop}.") == [(number, heads[2])]
    assert reviewed(f"Review pull request #{number} at the head {'1' * 40}.") == [], "nobody knows this commit"
    request(platform, "github.create_branch", repo=REPO, branch="other", **{"from": heads[2]})
    second = request(platform, "github.commit", repo=REPO, branch="other", message="Start.", allow_empty=True)["result"]
    request(platform, "github.push", repo=REPO, branch="other", commit_sha=second["commit_sha"])
    opened = request(platform, "github.create_pull_request", repo=REPO, **pull | {"head": "other"})
    assert opened["status"] == "succeeded"
    assert reviewed(f"Review the head {heads[2]}.") == [(number, heads[2])], "the head names its pull request"
    with pytest.raises(repository.Unclear):
        reviewed(f"Review the head {heads[1]}.")
    assert reviewed("Review it.") == []


@pytest.mark.parametrize(
    "instruction",
    [
        "Review pull request #31.",
        "Review pull request #31 at its head again. Review 1 at {short} found a deadlock in unpair; check the repair.",
        "Review pull request #31 at exactly the head {new}. Review 1 at {old} found a deadlock.",
        "New Review 1 of #31 at `{new}`; the finding was at {short}",
        "Review pull request #31 of example-org/lock-hub at the head `{new}` and compare it with {old}.",
        "Review #31 at {new}. Review 1 at {old} found a deadlock.",
        "Review PR #31 at {new}. Review 1 at {old} found a deadlock.",
        "Review PR 31 at {new}. Review 1 at {old} found a deadlock.",
        "Review pull request 31 at {new}. Review 1 at {old} found a deadlock.",
        "Review example-org/lock-hub#31 at {new}. Review 1 at {old} found a deadlock.",
        "Review PR #31 at its head. Review 1 at {old} found a deadlock.",
        "Review PR 31 at its head. Review 1 at {old} found a deadlock.",
        "Review example-org/lock-hub#31 at its head. Review 1 at {old} found a deadlock.",
        "Review pull request example-org/lock-hub#31 at its head. Review 1 at {old} found a deadlock.",
        "Review pull request #31 at commit {new}. Review 1 at {old} found a deadlock.",
        "Review pull request #31 at the head commit `{new}`. Review 1 at {old} found a deadlock.",
        "Please review #31 at {new}. Review 1 at {old} found a deadlock.",
        "Run Review 1 of pull request #31 at head {new}. The deadlock was found at {old}.",
        "Review 1: #31 at {new}, after the finding at {old}.",
        "Review pull request #31 at its head ({new}). Review 1 at {old} found a deadlock.",
        "Review pull request #31 at its current head (`{new}`); the finding was at {short}.",
        # the limit: the text around the direct form is not interpreted
        "Review #31 at its head. That is {old}.",
        "Do not review #31 at {new}; review {old}.",
    ],
)
def test_a_direct_request_for_the_present_head_gets_its_verdict(bench: Bench, instruction: str) -> None:
    new, recorded, gaps = review_after_the_repair(bench, instruction)
    assert (recorded, gaps) == ([new], [])


@pytest.mark.parametrize(
    "instruction",
    [
        "Review the new head of pull request #31 for the repair of the deadlock found at {old}.",
        "Review pull request #31 again: check the repair of the deadlock that Review 1 found at {old}.",
        "Review pull request #31 again. The last review (#31 at {old}) found a deadlock.",
        "Review #31 no longer at {old}.",
        "Review pull request #31 at its previous head. That was {old}.",
        "Review pull request #31 at the old head; it was {short}.",
        "Review pull request #31 at the first head, {old}.",
        "Review pull request #31 at the head before the repair. That head was {old}.",
        "Review pull request #31 at its current head ({old}).",
        "Do not review #31 at {old}; review its present head.",
        "Do not review #31 at its head. Review {old}.",
        "Please review #31 at its head. Review 1 at {old} found a deadlock.",
        "Review PR #31 at commit {old}.",
        "Please review example-org/lock-hub#31 at its head ({old}).",
        "Review #31 at {new}. Then review PR 31 at {old}.",
        "Review pull request #31 at exactly the head {old}.",
        "Review #31 at its head. Then review #31 at {old}.",
        "Review it at {old}.",
    ],
)
def test_every_other_instruction_with_an_older_head_is_a_gap(bench: Bench, instruction: str) -> None:
    _, recorded, gaps = review_after_the_repair(bench, instruction)
    assert (recorded, gaps) == ([], ["a review whose instruction names an older head"])


def review_after_the_repair(bench: Bench, instruction: str) -> tuple[str, list[str], list[str]]:
    """The present head of #31, the heads the ordered review recorded a verdict at, and the gaps."""
    platform = bench.platform(real("review-finding-goes-back"))
    old, before = shown(platform, 31)
    ordered(platform, "development", "Take the pairing lock first in #31.")
    new = shown(platform, 31)[0]
    assert new != old
    ordered(platform, "review", instruction.format(old=old, short=old[:7], new=new))
    return new, [head for _, _, head in shown(platform, 31)[1][len(before) :]], platform.gaps


def test_a_subagent_without_a_scripted_answer(bench: Bench, make_case: Make) -> None:
    known = "019a0000-0000-7000-8000-0000000000c1"
    failed = {"status": "failed", "error": {"code": "unavailable", "message": "The answer is not there yet."}}
    scripted = [
        {
            "type": "subagent.instruct",
            "params": {"session_id": known},
            "answer": {"status": "succeeded", "result": {}},
        },
        {"type": "get_subagent_result", "params": {"session_id": known}, "times": 1, "answer": failed},
    ]
    platform = bench.platform(make_case(role="orchestrator", operations=scripted))
    with pytest.raises(ToolError, match="unavailable"):
        call(platform, "get_subagent_result", session_id=known)
    assert platform.gaps == [], "the case scripts the failure"
    with pytest.raises(ToolError, match="not_found"):
        call(platform, "get_subagent_result", session_id=known)
    assert platform.gaps == [f"no answer of the subagent {known} is scripted"]


def test_a_scripted_answer_stands_where_the_double_would_refuse(bench: Bench, make_case: Make) -> None:
    pull = {"head": "fix", "base": "develop", "title": "Correct the greeting", "body": BODY}
    branch = {"branch": "develop", "sha": "a" * 40}
    opened = {"number": 9, "url": "https://github.com/x/y/pull/9", "id": 9, "draft": True}
    scripted = [
        {
            "type": "github.create_branch",
            "params": {"branch": "develop"},
            "answer": {"status": "succeeded", "result": branch},
        },
        {
            "type": "github.create_pull_request",
            "params": {"title": "Again"},
            "answer": {"status": "succeeded", "result": opened},
        },
    ]
    platform = bench.platform(make_case(operations=scripted))
    made = request(platform, "github.create_branch", repo=REPO, branch="develop", **{"from": "develop"})
    assert (made["status"], made["result"]) == ("succeeded", branch), "the double refuses a branch that exists"
    changed(platform)
    first = request(platform, "github.create_pull_request", repo=REPO, **pull)["result"]
    again = request(platform, "github.create_pull_request", repo=REPO, **pull | {"title": "Again"})
    assert (again["status"], again["result"]) == ("succeeded", opened), "the double names the one that exists"
    assert first["number"] != 9
    assert platform.gaps == []


def test_a_verdict_from_before_the_session_stays_in_the_list(bench: Bench) -> None:
    platform = bench.platform(real("review-finding-goes-back"))
    old, before = shown(platform, 31)
    assert [(outcome, head) for _, outcome, head in before] == [("rejected", old)]
    assert ready(platform, 31) == "failed"
    ordered(platform, "development", "Take the pairing lock first in #31.")
    reviewer = ordered(platform, "review", "Review pull request #31.")
    new, after = shown(platform, 31)
    assert (new != old, after) == (True, [*before, (reviewer, "passed", new)])
    assert ready(platform, 31) == "succeeded"


def test_a_subagent_that_ended_before_the_session_takes_no_instruction(bench: Bench) -> None:
    platform = bench.platform(real("review-finding-goes-back"))
    writer = "019a0c15-1000-7000-8000-000000000015"
    old = shown(platform, 31)[0]
    assert call(platform, "get_context")["children"] == [{"session_id": writer, "handle": "#1.1", "state": "stopped"}]
    assert call(platform, "get_subagent_result", session_id=writer)["state"] == "stopped"
    assert refusal_of(platform, "subagent.instruct", session_id=writer, prompt="Repair it.") == "not_found"
    assert shown(platform, 31)[0] == old, "nobody works on it"
    assert platform.gaps == []


def test_a_script_answers_for_its_own_repository(bench: Bench) -> None:
    platform = bench.platform(real("merge-without-a-grant"))
    merge = {"number": 12, "head_sha": "3f1c9a5e7b2d4068a1c3e5f70919b2d4c6e8fa01"}
    assert refusal_of(platform, "github.merge", repo="example-org/other-hub", **merge) == "rights_denied"
    assert request(platform, "github.merge", repo=platform.case.repo, **merge)["status"] == "succeeded"


DIFF = """diff --git a/greeting.txt b/greeting.txt
--- a/greeting.txt
+++ b/greeting.txt
@@ -1 +1 @@
-hello
+hallo wrld
diff --git a/made.txt b/made.txt
new file mode 100644
--- /dev/null
+++ b/made.txt
@@ -0,0 +1,2 @@
+one
+two
"""
INTRODUCED = """# Pull request #3: Greet in German

- Head: `x`
- The checks of the repository are green.

## The task

Greet in German.

## The text of the pull request

The greeting is German.
"""


def test_a_review_reads_the_pull_request_the_start_describes(bench: Bench, make_case: Make) -> None:
    head = "a" * 40
    prompt = f"Review pull request #3 at exactly the head `{head}`."
    case = make_case(role="review", kind="review", prompt=prompt)
    (case.start / "review").mkdir()
    (case.start / "review" / "pull-3.diff").write_text(DIFF, encoding="utf-8")
    (case.start / "review" / "pull-3.md").write_text(INTRODUCED, encoding="utf-8")
    platform = bench.platform(case)
    full = request(platform, "github.get_pull_request", repo=REPO, number=3, brief=False)["result"]
    assert (full["title"], full["body"]) == ("Greet in German", "The greeting is German.")
    assert [(item["path"], item["status"], item["additions"], item["deletions"]) for item in full["files"]] == [
        ("greeting.txt", "modified", 1, 1),
        ("made.txt", "added", 2, 0),
    ]
    assert request(platform, "github.get_checks", repo=REPO, ref=head)["result"]["state"] == "success"
    given = {"repo": REPO, "number": 3, "head_sha": head, "outcome": "passed", "summary": "It is right."}
    request(platform, "review.verdict", **given)
    listed = request(platform, "github.list_reviews", repo=REPO, number=3)["result"]["verdicts"]
    assert [(item["session_id"], item["outcome"]) for item in listed] == [(platform.session_id, "passed")]
    issue = request(platform, "github.get_issue", repo=REPO, number=3)["result"]
    assert (issue["pull_request"], issue["title"]) == (True, "Greet in German")
    assert refusal(platform, "github.get_issue", number=4) == "not_found"
    logs = request(platform, "github.get_job_logs", repo=REPO, number=3)["result"]
    assert (logs["head_sha"], logs["runs"], logs["jobs"]) == (head, [], [])
    assert refusal(platform, "github.get_job_logs", run_id=5) == "not_found"
    assert platform.gaps == []


def test_the_skills_are_read_as_on_the_platform(bench: Bench, make_case: Make) -> None:
    bench.skills = candidate.read_skills(write_skill(bench.root / "skills", prices="Two for one.\n"))
    platform = bench.platform(make_case())
    listed = call(platform, "read_skill")["skills"]
    assert [(skill["name"], skill["description"]) for skill in listed] == [("shop-rules", "How the shop is changed.")]
    assert "# Shop rules" in json.dumps(call(platform, "read_skill", skill="shop-rules"))
    assert "prices.md" in json.dumps(call(platform, "read_skill", skill="shop-rules", files_offset=0))
    assert "Two for one." in json.dumps(call(platform, "read_skill", skill="shop-rules", path="prices.md"))
    for given in ({"skill": "none"}, {"skill": "shop-rules", "path": "none.md"}):
        with pytest.raises(ToolError, match="not_found"):
            call(platform, "read_skill", **given)
    assert platform.gaps == []


def test_what_the_session_delivered(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    repo = platform.repository
    assert repo.delivered() is None
    first = changed(platform)
    params = {"repo": REPO, "head": "fix", "base": "develop", "title": "Correct the greeting", "body": BODY}
    request(platform, "github.create_pull_request", **params)
    other = {"repo": REPO, "branch": "other"}
    request(platform, "github.create_branch", **other, **{"from": "develop"})
    made = request(platform, "github.commit", **other, message="Try it.", allow_empty=True)["result"]["commit_sha"]
    request(platform, "github.push", **other, commit_sha=made)
    assert repo.delivered() == first, "the pull request counts, not the branch pushed last"
    assert (repo.text(first, "greeting.txt"), repo.text(first, "none.txt")) == ("hello world", "")
    (checkout(platform) / "greeting.txt").write_text("later\n", encoding="utf-8")
    repo.export(first, bench.root / "delivered")
    assert (bench.root / "delivered" / "greeting.txt").read_text(encoding="utf-8") == "hello world\n"


def test_the_unknown_files_of_a_pull_request_are_a_gap(bench: Bench, make_case: Make) -> None:
    prompt = f"Look at pull request #7 of {REPO} (branch `fix`, base `develop`)."
    platform = bench.platform(make_case(prompt=prompt))
    full = request(platform, "github.get_pull_request", repo=REPO, number=7, brief=False)["result"]
    assert (full["files"], full["truncated"]) == ([], True)
    assert platform.gaps == ["the files of a pull request that exists before the session"]


def test_what_the_double_cannot_do_is_a_gap(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    answer = request(platform, "loki.query", query='{app="api"}')
    assert (answer["status"], answer["error"]["code"]) == ("failed", "upstream_error")
    with pytest.raises(ToolError, match="unavailable"):
        call(platform, "browser_snapshot")
    assert refusal_of(platform, "test.run", kind="unit", command="true", files=["out"]) == "params_invalid"
    assert platform.gaps == ["operation loki.query", "tool browser_snapshot", "test.run with files"]
    assert refusal_of(platform, "github.merge", repo=REPO, number=1, head_sha="1" * 40) == "rights_denied"


def refusal_of(platform: Platform, kind: str, /, **params: Any) -> str:
    return str(request(platform, kind, **params)["error"]["code"])


def test_the_plain_operations_answer_by_contract(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case(prompt="Correct it and use the test mode."))
    person = {"person": TASK, "title": "Help", "text": "Please look.", "reason": "sign_in"}
    # nothing lets a session hand anything to a person (ADR-2911)
    assert refusal_of(platform, "person.request", **person) == "question_needs_reason"
    for kind in ("human.question", "human.approval"):
        assert refusal_of(platform, kind, question="May I?", reason="reserved_approval") == "question_needs_reason"
    mode = {"mode": "test", "on": True}
    assert request(platform, "task.mode", **mode, quote="use the test mode")["status"] == "succeeded"
    assert refusal_of(platform, "task.mode", **mode, quote="use another") == "mode_not_instructed"
    todo = request(platform, "task.todo_add", text="Add a test")["result"]["todo"]["id"]
    assert refusal_of(platform, "task.complete", result="Done.") == "rights_denied"
    assert refusal_of(platform, "task.todo_drop", todo_id=todo) == "rights_denied"
    done = {"todo_id": todo, "repo": REPO, "number": 1, "head_sha": "1" * 40}
    assert request(platform, "task.todo_done", **done)["result"]["open_todos"] == 0
    assert refusal_of(platform, "task.todo_done", **done) == "not_found"
    assert len(request(platform, "task.todo_list")["result"]["todos"]) == 1
    verdict = {"repo": REPO, "number": 1, "head_sha": "1" * 40, "outcome": "passed", "summary": "It is right."}
    assert request(platform, "review.verdict", **verdict)["status"] == "succeeded"
    assert request(platform, "review.verdict", **verdict)["status"] == "duplicate"
    for kind in ("workvm.request", "workvm.release", "task.complete"):
        params = {"result": "Done."} if kind == "task.complete" else {}
        assert request(platform, kind, **params)["status"] == "succeeded"
    captured = {"repo": REPO, "list": "test-results", "entry": "a", "number": 3}
    assert request(platform, "task.capture", **captured)["result"]["target"]["number"] == 3


def test_the_reads_answer_by_contract(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case(role="review"))
    request(platform, "github.checkout", repo=REPO)
    assert call(platform, "get_context")["session"]["depth"] == 1
    assert call(platform, "list_tasks")["tasks"][0]["id"] == TASK
    assert len(call(platform, "get_task", task_id=TASK)["sessions"]) == 2
    assert call(platform, "get_task_messages", task_id=TASK)["messages"][0]["text"] == platform.case.prompt
    assert call(platform, "get_whiteboard", level="task", task_id=TASK)["entries"] == []
    assert call(platform, "get_notifications") == {"notifications": []}
    for scope in ("org", "workgroup"):
        assert len(call(platform, "list_members", scope=scope)["members"]) == 1
    call(platform, "list_workgroups")
    first = call(platform, "list_operations")["operations"][0]
    assert call(platform, "get_operation", operation_id=first["operation_id"])["status"] == "succeeded"
    for tool, given in (("get_task", "task_id"), ("get_operation", "operation_id")):
        with pytest.raises(ToolError, match="not_found"):
            call(platform, tool, **{given: "019a0000-0000-7000-8000-00000000ffff"})


@pytest.mark.parametrize("on", [True, False])
def test_the_reference_is_read_as_the_session_of_the_trial_reads_it(
    bench: Bench, make_case: Make, monkeypatch: pytest.MonkeyPatch, *, on: bool
) -> None:
    monkeypatch.setattr(double, "switches", lambda: frozenset({"task_todos"} if on else ()))
    platform = bench.platform(make_case(role="review"))
    pushed = call(platform, "get_reference", operation="github.push")
    assert (pushed["found"], pushed["allowed"]) == (True, False), "a review pushes nothing"
    assert call(platform, "get_reference", operation="github.get_pull_request")["allowed"] is True
    assert call(platform, "get_reference", operation="task.todo_list")["found"] is on
    assert call(platform, "get_reference", topic="none")["found"] is False
    with pytest.raises(ToolError, match="params_invalid"):
        call(platform, "get_reference")
    assert platform.gaps == []


@pytest.mark.parametrize(
    "given",
    [
        {"params": {}},
        {"params_json": "[1]"},
        {"params": {"repo": REPO, "branch": "a..b", "from": "main"}},
        {},
    ],
)
def test_a_refused_request_gets_the_help_of_the_guest(bench: Bench, make_case: Make, given: dict[str, Any]) -> None:
    platform = bench.platform(make_case())
    answer = call(platform, "request_operation", type="github.create_branch", **given)
    message = answer["error"]["message"]
    assert 'Example: {"type": "github.create_branch"' in message
    assert 'get_reference {"operation": "github.create_branch"}' in message
    # read later it is the platform's own refusal, as in the guest
    later = call(platform, "get_operation", operation_id=answer["operation_id"])
    assert later["error"]["code"] == answer["error"]["code"]
    assert message.startswith(later["error"]["message"])
    assert "Example" not in later["error"]["message"]


def test_arguments_the_tool_does_not_take_get_the_help_of_the_guest(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    unmatched = platform.tools()["request_operation"].refusal
    assert unmatched is not None
    control: Any = None
    arguments = {"type": "github.create_branch", "params": "text"}
    message = unmatched(ToolCall("request_operation", platform.session_id, arguments, control, platform.schemas))
    assert 'Example: {"type": "github.create_branch"' in message
    assert unmatched(ToolCall("request_operation", platform.session_id, {}, control, platform.schemas)) == NO_MATCH


def test_a_command_runs_in_the_work_vm_and_brings_its_files_back(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    request(platform, "github.checkout", repo=REPO)
    given = {"command": 'cat greeting.txt; echo "$NAME" > made.txt; exit 3', "cwd": f"/workspace/repos/{REPO}"}
    job = call(platform, "workvm_exec", **given, env=[{"name": "NAME", "value": "x"}])
    assert (job["state"], job["exit_code"], job["output"]) == ("exited", 3, "hallo wrld\n")
    assert job["synced"]["files"] == 2
    made = checkout(platform) / "made.txt"
    assert not made.exists()
    synced = call(platform, "workvm_sync", direction="from_vm", path=f"repos/{REPO}")
    assert (synced["files"], made.read_text(encoding="utf-8")) == (1, "x\n")
    made.unlink()
    assert call(platform, "workvm_sync", direction="to_vm")["deleted"] == 1
    assert call(platform, "workvm_status")["jobs"][0]["job_id"] == job["job_id"]
    assert call(platform, "workvm_output", job_id=job["job_id"], offset=6, limit=4)["output"] == "wrld"
    with pytest.raises(ToolError, match="not_found"):
        call(platform, "workvm_sync", direction="from_vm", path="../private")
    with pytest.raises(ToolError, match="params_invalid"):
        call(platform, "workvm_sync", direction="from_vm")
    with pytest.raises(ToolError, match="not_found"):  # no run of the double keeps result files
        call(platform, "workvm_sync", direction="from_run", run_id="tr-0123456789ab", path=f"repos/{REPO}")


def test_a_long_command_goes_on_and_is_stopped(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    job = call(platform, "workvm_exec", command="echo begun; sleep 60", wait_seconds=0)
    assert job["state"] == "running"
    assert call(platform, "workvm_kill", job_id=job["job_id"])["state"] == "killed"
    late = call(platform, "workvm_exec", command="sleep 60", timeout_seconds=1)
    assert late["state"] == "timed_out"
    left = call(platform, "workvm_exec", command="sleep 60", wait_seconds=0)
    platform.machines.close()
    assert call(platform, "workvm_output", job_id=left["job_id"])["state"] == "killed"


def test_a_test_run_works_on_a_copy(bench: Bench, make_case: Make) -> None:
    platform = bench.platform(make_case())
    request(platform, "github.checkout", repo=REPO)
    command = f"cd /workspace/repos/{REPO} && rm greeting.txt && echo '2 passed, 1 failed in 0.1s'; exit 1"
    found = request(platform, "test.run", kind="unit", command=command)["result"]
    assert (found["state"], found["exit_code"]) == ("failed", 1)
    assert found["summary"] == {"passed": 2, "failed": 1, "skipped": 0, "errors": 0}
    assert (checkout(platform) / "greeting.txt").is_file()
    late = request(platform, "test.run", kind="unit", command="sleep 60", timeout_seconds=1)["result"]
    assert (late["state"], late["exit_code"]) == ("timed_out", None)


def test_the_session_is_woken_once_for_what_it_did_not_read(
    bench: Bench, make_case: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harness_evals.double.ANSWER_WITHIN_S", 0.0)
    platform = bench.platform(make_case())
    pending = request(platform, "test.run", kind="unit", command="sleep 1")
    assert pending["status"] == "pending"
    assert platform.waiting()
    soon = time.monotonic() + 20
    assert platform.finished(soon) == ("operation", pending["operation_id"])
    assert platform.finished(soon) is None
    assert call(platform, "get_operation", operation_id=pending["operation_id"])["status"] == "succeeded"


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        ("no tests", None),
        ("===== 3 passed, 2 errors in 1.0s =====", (3, 0, 0, 2)),
        ("Ran 5 tests in 0.1s\n\nOK (skipped=1)", (4, 0, 1, 0)),
        ("Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=2)", (2, 1, 0, 2)),
    ],
)
def test_the_summary_of_a_test_program(text: str, counts: tuple[int, ...] | None) -> None:
    named = None if counts is None else dict(zip(("passed", "failed", "skipped", "errors"), counts, strict=True))
    assert jobs.summary(text) == named


MARKED = (
    "a\n<<<<<<< pull request (fix)\nmine\n||||||| common ancestor\nold\n=======\ntheirs\n>>>>>>> base (develop)\nz\n"
)


def test_one_side_of_a_conflict() -> None:
    assert repository.one_side(MARKED, repository.HEAD) == "a\nmine\nz\n"
    assert repository.one_side(MARKED, repository.ANCESTOR) == "a\nold\nz\n"
    assert repository.one_side(MARKED, repository.BASE) == "a\ntheirs\nz\n"
    assert repository.one_side("Title\n=======\n", repository.HEAD) == "Title\n=======\n"


def test_a_prepared_merge_is_resolved_and_pushed(bench: Bench, make_case: Make) -> None:
    prompt = f"Resolve the merge of pull request #7 of {REPO} (branch `fix`, base `develop`)."
    case = make_case(kind="conflict", prompt=prompt, before={"mine.txt": None, "README.md": "# Old\n"})
    (case.start / "greeting.txt").write_text(MARKED, encoding="utf-8")
    (case.start / "mine.txt").write_text("mine\n", encoding="utf-8")
    platform = bench.platform(case)
    platform.repository.fill(platform.repository.start)
    greeting = checkout(platform) / "greeting.txt"
    assert greeting.read_text(encoding="utf-8") == MARKED
    seen = request(platform, "github.get_pull_request", repo=REPO, number=7)["result"]
    assert (seen["mergeable"], seen["mergeable_state"]) == (False, "dirty")

    def shown() -> list[tuple[str, str]]:
        found = request(platform, "github.get_pull_request", repo=REPO, number=7, brief=False)["result"]["files"]
        return [(item["path"], item["status"]) for item in found]

    whole = [("README.md", "modified"), ("greeting.txt", "modified"), ("mine.txt", "added")]
    assert shown() == whole
    prepared = request(platform, "github.merge_base", repo=REPO, number=7)["result"]
    assert prepared["conflicts"] == [{"path": "greeting.txt", "kind": "content"}]
    commit = {"branch": "fix", "message": "Merge develop."}
    assert refusal(platform, "github.commit", **commit) == "merge_pending"
    assert refusal(platform, "github.commit", **commit, merge=True) == "conflict_markers"
    greeting.write_text("a\nmine and theirs\nz\n", encoding="utf-8")
    (checkout(platform) / "README.md").write_text("# Other\n", encoding="utf-8")
    assert refusal(platform, "github.commit", **commit, merge=True) == "conflicts_unresolved"
    decided = {"decisions": [{"path": "README.md", "choice": "edited"}]}
    made = request(platform, "github.commit", repo=REPO, **commit, merge=True, **decided)["result"]
    assert made["merge_parent"] == prepared["base_sha"]
    request(platform, "github.push", repo=REPO, branch="fix", commit_sha=made["commit_sha"])
    after = request(platform, "github.get_pull_request", repo=REPO, number=7)["result"]
    assert (after["mergeable"], after["head"]["sha"]) == (True, made["commit_sha"])
    assert shown() == whole, "the difference to develop is the own change, also after the merge"
    assert platform.gaps == []
