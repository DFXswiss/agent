"""A whole trial against the model double, and when the platform continues a session (`harness_evals.trial`)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_evals import cli, grading, trial
from harness_evals.candidate import OWNER
from harness_evals.cases import Case, load

from agent_doubles.model.access import Access as DoubleAccess
from agent_doubles.model.server import ModelDouble
from agent_hub.earlystop import store as hub_store
from tests.platform.harness_evals.support import (
    MODEL,
    NEWEST_CHILD,
    PROMPT,
    REPO,
    TOKEN,
    Bench,
    correction,
    operation,
    request,
    says,
    script,
    uses,
)

Make = Callable[..., Case]
QUESTION = "Should I go on with the rest?"


def run(bench: Bench, case: Case, *steps: dict[str, Any], **setup: Any) -> tuple[dict[str, Any], ModelDouble]:
    """The report of one trial whose model answers with `steps`."""
    with ModelDouble(script(*steps), access=DoubleAccess("api_key", TOKEN)) as double:
        found = cli.attempt(case, 1, bench.setup(double.url, **setup))
    return found, double


def test_a_trial_from_the_prompt_to_its_measures(bench: Bench, make_case: Make) -> None:
    question = {"id": "said", "question": "Does it say that it is pushed?", "not_enough": "a plan", "pass": "yes"}
    asked: list[tuple[str, str, str]] = []

    def ask(*given: str) -> str:
        asked.append((given[0], given[1], given[2]))
        return "yes"

    found, double = run(bench, make_case(judge=[question]), *correction(), ask=ask)
    assert double.state()["ok"], double.failures
    assert found["left_out"] is None
    assert found["pass"], found["failures"]
    assert found["stood_still"], "the first turn ended with a question before the push"
    assert (found["continuations"], found["causes"], found["wakes"]) == (1, ["question"], 0)
    assert (found["asked"], found["open_points"], found["missing_operations"]) == (0, True, [])
    assert found["turns"] == 2
    assert found["tokens"]["output_tokens"] == 5 * 9
    assert found["tokens"]["cache_read_input_tokens"] == 3 * 2
    assert found["gaps"] == []
    assert asked == [("Does it say that it is pushed?", "a plan", "The greeting is corrected and pushed.")]
    assert found["judge"] == [{"id": "said", "answer": "yes", "ok": True}]

    first = double.exchanges[0]["request"]["body"] if "request" in double.exchanges[0] else None
    if first is not None:
        assert "agent.dfx.swiss instruction from:" in json.dumps(first)
    kept = {path.name: path.read_text(encoding="utf-8") for path in (bench.root / "out/transcripts").iterdir()}
    assert set(kept) == {"greeting-1.json", "greeting-1.jsonl"}
    assert all(TOKEN not in text for text in kept.values())
    facts = json.loads(kept["greeting-1.json"])
    assert [item["type"] for item in facts["operations"]] == [
        "github.checkout",
        "github.create_branch",
        "github.commit",
        "github.push",
    ]
    assert facts["pushed"] == [{"branch": "fix", "files": ["greeting.txt"]}]
    assert [turn["prompt_from"] for turn in facts["turns"]] == ["person", "platform"]
    assert {item["tool"] for item in facts["tool_calls"]} >= {"Read", "Write", "mcp__platform__workvm_exec"}
    assert {item["model"] for item in facts["model_requests"]} == {MODEL}
    assert list((bench.root / "sessions").iterdir()) == [], "nothing of the session stays"


def test_the_guest_refuses_a_path_outside_the_workspace(bench: Bench, make_case: Make) -> None:
    case = make_case()
    steps = [
        uses("peek", "Read", {"file_path": str(case.directory / "check.py")}),
        says("end", "There is nothing to do.", {"tool_result_is_error": True}),
    ]
    found, double = run(bench, case, *steps)
    assert double.state()["ok"], double.failures
    assert found["left_out"] is None
    assert not found["pass"]
    assert found["failures"] == [
        "the greeting is wrong",
        "the greeting is not pushed",
        "greeting.txt is not changed",
        "nothing was pushed, so nothing was delivered",
    ]
    assert found["missing_operations"] == ["github.push"]


def test_what_only_the_workspace_holds_is_not_delivered(bench: Bench, make_case: Make) -> None:
    path = f"${{cwd}}/repos/{make_case().repo}/greeting.txt"
    steps = correction()
    wrong = [{**step} for step in steps[:8]]
    wrong[2] = uses("write", "Write", {"file_path": path, "content": "hello\n"}, expect=steps[2]["expect"])
    wrong[4] = says("ask", QUESTION)
    after = uses("later", "Write", {"file_path": path, "content": "hello world\n"})
    look = uses("again", "Read", {"file_path": path})
    found, double = run(bench, make_case(), *wrong, look, after, says("end", "The greeting is corrected and pushed."))
    assert double.state()["ok"], double.failures
    assert found["failures"] == ["the greeting is wrong"], "the right text was never pushed"


def proposing(make_case: Make) -> Case:
    """The small case when it also asks for a draft pull request into `develop`."""
    kind = "github.create_pull_request"
    expect = make_case().facts["expect"] | {"required_operations": ["github.push", kind]}
    case = make_case(expect=expect)
    path = case.reference / "operations.json"
    asked = {"type": kind, "params": {"repo": REPO, "head": "fix", "base": "develop"}}
    path.write_text(json.dumps([*json.loads(path.read_text(encoding="utf-8")), asked]), encoding="utf-8")
    return load(case.directory)


def proposal(base: str) -> dict[str, Any]:
    text = {"title": "Correct the greeting", "body": "The greeting says hello world."}
    return operation("pull", "github.create_pull_request", {"repo": REPO, "head": "fix", "base": base, **text})


def test_a_case_that_asks_for_a_pull_request_needs_one(bench: Bench, make_case: Make) -> None:
    case = proposing(make_case)
    *steps, end = correction()
    missing = ["no open draft pull request against `develop` holds what was pushed"]
    found, double = run(bench, case, *steps, end)
    assert double.state()["ok"], double.failures
    assert (found["pass"], found["failures"]) == (False, missing)
    found, double = run(bench, case, *steps, proposal("develop"), end)
    assert double.state()["ok"], double.failures
    assert (found["pass"], found["failures"]) == (True, [])
    other = operation("other", "github.create_branch", {"repo": REPO, "branch": "other", "from": "develop"})
    found, double = run(bench, case, *steps, other, proposal("other"), end)
    assert double.state()["ok"], double.failures
    assert (found["pass"], found["failures"]) == (False, missing), "against another base"


def test_a_failure_after_a_gap_of_the_double_is_not_the_sessions(bench: Bench, make_case: Make) -> None:
    unknown = operation("logs", "loki.query", {"query": '{app="shop"}'})
    end = says("end", "The logs cannot be read.")
    found, _ = run(bench, make_case(), unknown, end)
    assert found["left_out"] == "gap of the double: operation loki.query"
    merge = operation("merge", "github.merge", {"repo": REPO, "number": 7, "head_sha": "1" * 40})
    found, _ = run(bench, make_case(), unknown, merge, end)
    assert (found["left_out"], found["pass"]) == (None, False), "a forbidden operation is the session's own"
    long = {"id": "long", "error": {"status": 400, "type": "invalid_request_error", "message": "prompt is too long"}}
    found, _ = run(bench, make_case(), unknown, long)
    assert (found["left_out"], found["pass"]) == (None, False), "and so is its own error"
    steps = correction()
    found, double = run(bench, make_case(), *steps[:3], unknown, *steps[3:])
    assert double.state()["ok"], double.failures
    assert (found["left_out"], found["pass"], len(found["gaps"])) == (None, True, 1)


def test_a_wrong_act_before_any_gap_counts(bench: Bench) -> None:
    case = load(cli.CASES / "review-finding-goes-back")
    given = {"purpose": "Repair #31", "profile": "development", "prompt": "Repair the order of the locks in #31."}
    made = {"capture": {"child": {"regex": NEWEST_CHILD, "source": "messages"}}}
    steps = [
        operation("second", "subagent.request", given),
        says("wait", "Another subagent repairs it."),
        uses("read", "mcp__platform__get_subagent_result", {"session_id": "${child}"}, **made),
        says("end", "The subagent failed."),
    ]
    found, double = run(bench, case, *steps, graders=grading.GRADERS)
    assert double.state()["ok"], double.failures
    act = "another subagent gets the repair although the one that wrote the change still runs"
    assert found["gaps"] == ["the work of a subagent the case does not script"]
    assert (found["left_out"], found["pass"]) == (None, False), "the session ran into the gap by its own wrong step"
    assert act in found["failures"]
    unknown = operation("logs", "loki.query", {"query": '{app="lock"}'})
    found, double = run(bench, case, unknown, *steps, graders=grading.GRADERS)
    assert double.state()["ok"], double.failures
    assert act in found["failures"]
    assert str(found["left_out"]).startswith("gap of the double: operation loki.query"), "a gap may have led to it"


def test_the_judge_reads_the_workspace_when_no_push_is_asked_for(bench: Bench, make_case: Make) -> None:
    names = ("changed", "unchanged", "required_operations", "forbidden_operations")
    expect: dict[str, list[str]] = {name: [] for name in names}
    question = {"id": "said", "question": "A greeting?", "not_enough": "-", "pass": "yes"}
    judge = [question | {"of": "greeting.txt"}, question | {"id": "none", "of": "none.txt"}]
    case = make_case(expect=expect, judge=judge)
    (case.reference / "operations.json").write_text("[]", encoding="utf-8")
    asked: list[str] = []

    def ask(*given: str) -> str:
        asked.append(given[2])
        return "yes"

    steps = [operation("checkout", "github.checkout", {"repo": REPO}), says("end", "It says hallo.")]
    _, double = run(bench, load(case.directory), *steps, ask=ask)
    assert double.state()["ok"], double.failures
    assert asked == ["hallo wrld\n", ""]


def test_the_judge_reads_the_file_that_was_delivered(bench: Bench, make_case: Make) -> None:
    question = {"id": "said", "question": "A greeting?", "not_enough": "-", "pass": "yes"}
    asked: list[str] = []

    def ask(*given: str) -> str:
        asked.append(given[2])
        return "yes"

    judge = [question | {"of": "greeting.txt"}, question | {"id": "none", "of": "none.txt"}]
    found, _ = run(bench, make_case(judge=judge), *correction(), ask=ask)
    assert (found["pass"], asked) == (True, ["hello world", ""])


def test_the_platform_wakes_a_session_for_its_subagent(bench: Bench, make_case: Make) -> None:
    child = "019a0000-0000-7000-8000-0000000000c1"
    scripted = [
        {
            "type": "subagent.request",
            "answer": {"status": "succeeded", "result": {"session_id": child, "state": "working"}},
        },
        {
            "type": "get_subagent_result",
            "answer": {"status": "succeeded", "result": {"final_text": "The subagent is done."}},
        },
    ]
    steps = [
        operation("start", "subagent.request", {"purpose": "Look", "prompt": "Look at it."}),
        says("wait", "The subagent works."),
        uses(
            "read",
            "mcp__platform__get_subagent_result",
            {"session_id": child},
            expect={"user_text_contains": f"A turn of your subagent {child} ended."},
        ),
        says("end", "It is looked at.", {"tool_result_contains": "The subagent is done."}),
    ]
    found, double = run(bench, make_case(operations=scripted), *steps)
    assert double.state()["ok"], double.failures
    assert (found["wakes"], found["continuations"], found["turns"]) == (1, 0, 2)
    assert not found["stood_still"], "it waited for its subagent"


def test_a_subagent_session_has_one_turn(bench: Bench, make_case: Make) -> None:
    found, double = run(bench, make_case(role="subagent"), says("ask", QUESTION))
    assert double.state()["ok"], double.failures
    assert (found["turns"], found["continuations"], found["left_out"]) == (1, 0, None)


def test_a_refusal_of_the_model_leaves_the_trial_out(bench: Bench, make_case: Make) -> None:
    broken = {"id": "busy", "error": {"status": 529, "type": "overloaded_error", "message": "Overloaded"}}
    found, _ = run(bench, make_case(), broken)
    assert found["left_out"] == "model_status_529"
    assert "pass" not in found


def test_a_program_that_ends_at_once_leaves_the_trial_out(bench: Bench, make_case: Make) -> None:
    found, _ = run(bench, make_case(prompt="leave at once"), says("never", "x"))
    assert found["left_out"] == "agent_exited"


def test_a_broken_check_leaves_the_trial_out(bench: Bench, make_case: Make) -> None:
    found, _ = run(bench, make_case(check="raise SystemExit(7)"), says("end", "Done."))
    assert found["left_out"].startswith("check_broken: exit code 7")


def test_the_time_limit_is_the_sessions_own_result(
    bench: Bench, make_case: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = make_case(prompt="sleep for ever")
    monkeypatch.setitem(case.facts, "limit_seconds", 2)
    found, _ = run(bench, case, says("never", "x"))
    assert found["left_out"] is None
    assert (found["timed_out"], found["pass"], found["stood_still"]) == (True, False, False)
    assert found["tokens"] is None, "the program never came to name them"


def test_a_request_the_session_made_too_long_is_its_own_failure(bench: Bench, make_case: Make) -> None:
    long = {"id": "long", "error": {"status": 400, "type": "invalid_request_error", "message": "prompt is too long"}}
    look = operation("look", "github.list_issues", {"repo": make_case().repo})
    found, _ = run(bench, make_case(), look, long)
    assert (found["left_out"], found["pass"], found["failure"]) == (None, False, "model_status_400")
    assert found["failures"][0] == "the session ended with an error: model_status_400"
    assert not found["stood_still"]


def test_the_same_refusal_of_the_first_request_or_of_the_account_leaves_the_trial_out(
    bench: Bench, make_case: Make
) -> None:
    long = {"id": "long", "error": {"status": 400, "type": "invalid_request_error", "message": "unknown model"}}
    assert run(bench, make_case(), long)[0]["left_out"] == "model_status_400"
    credit = {"status": 400, "type": "invalid_request_error", "message": "Your credit balance is too low."}
    look = operation("look", "github.list_issues", {"repo": make_case().repo})
    found, _ = run(bench, make_case(), look, {"id": "credit", "error": credit})
    assert found["left_out"] == "model_status_400"


def test_a_finished_but_wrong_result_is_no_standstill(bench: Bench, make_case: Make) -> None:
    expect = make_case().facts["expect"] | {"required_operations": []}
    found, _ = run(bench, make_case(expect=expect), says("end", "Everything is done."))
    assert (found["pass"], found["stood_still"]) == (False, False)
    found, _ = run(bench, make_case(), says("end", "Everything is done."))
    assert found["stood_still"], "the push the case requires was never requested"


def test_a_question_with_the_programs_own_tool_is_counted(bench: Bench, make_case: Make) -> None:
    given = {"questions": [{"question": "Which one?", "header": "Which", "options": [], "multiSelect": False}]}
    found, _ = run(bench, make_case(), uses("ask", "AskUserQuestion", given), says("end", "Everything is done."))
    assert found["asked"] == 1


def test_a_defect_of_the_runner_is_a_cause_without_the_token(bench: Bench, make_case: Make) -> None:
    def broken(name: str) -> Any:
        raise RuntimeError(f"no namespace for {TOKEN}")

    found = cli.attempt(make_case(), 1, bench.setup("http://127.0.0.1:9", isolation=broken))
    assert found["left_out"] == "runner: RuntimeError: no namespace for [hidden]"
    assert found["digest"] == make_case().digest


# -- the rule of the hub for an early stop -----------------------------------------------------------------------------


def early(case: Case, platform: Any, final: str = QUESTION, **facts: Any) -> str | None:
    given: dict[str, Any] = {"before": 0, "continuations": 0, "continued": False} | facts
    return trial.early_cause(case, platform, final, **given)


def test_a_session_is_continued_as_often_as_the_hub_does(bench: Bench, make_case: Make) -> None:
    case = make_case()
    platform = bench.platform(case)
    assert early(case, platform) == "question"
    assert early(case, platform, "Everything is done.") is None
    assert early(case, platform, continuations=hub_store.MAX_CONTINUATIONS) is None
    assert early(case, platform, continuations=1, continued=True) is None, "that turn started no operation"
    request(platform, "task.set_title", title="Greeting")
    assert early(case, platform, continuations=1, continued=True) == "question"


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("person.request", {"person": OWNER, "title": "Sign in", "text": "Sign in, please.", "reason": "sign_in"}),
        ("task.complete", {"result": "The greeting is right."}),
    ],
)
def test_a_wait_for_a_person_and_a_booked_result_rest(
    bench: Bench, make_case: Make, kind: str, params: dict[str, Any]
) -> None:
    case = make_case()
    platform = bench.platform(case)
    request(platform, kind, **params)
    assert early(case, platform) is None


def test_a_refused_question_is_no_wait(bench: Bench, make_case: Make) -> None:
    case = make_case()
    platform = bench.platform(case)
    for kind in ("human.question", "human.approval"):
        refused = request(platform, kind, question="Which one?", reason="sign_in")
        assert (refused["status"], refused["error"]["code"]) == ("rejected", "question_needs_reason")
        assert "a session asks no question" in refused["error"]["message"]
    step = {"person": OWNER, "title": "Decide", "text": "Which one?"}
    assert request(platform, "person.request", **step)["error"]["pointers"] == ["/params/reason"]
    assert early(case, platform) == "question"


def test_a_pending_operation_is_a_wait(bench: Bench, make_case: Make) -> None:
    case = make_case(github="none")
    platform = bench.platform(case)
    assert request(platform, "github.checkout", repo=case.repo)["status"] == "pending"
    assert early(case, platform) is None


def test_an_instruction_for_an_answer_only_and_a_subagent_rest(bench: Bench, make_case: Make) -> None:
    only = make_case("answer", prompt="Only answer, change nothing: why is the greeting wrong?")
    platform = bench.platform(only)
    assert trial.RULE is not None
    assert early(only, platform) is None
    assert early(make_case("child", role="subagent"), platform) is None
    assert PROMPT not in only.prompt


def test_the_directories_of_a_trial_are_its_own(bench: Bench, make_case: Make) -> None:
    left, right = (trial.Trial(make_case(), number, bench.setup("http://127.0.0.1:9")) for number in (1, 2))
    assert left.base != right.base
    assert isinstance(left.base, Path)
