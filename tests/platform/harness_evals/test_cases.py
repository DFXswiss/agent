"""The cases, the harness they get and how a result is judged (`cases`, `candidate`, `grading`)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_evals import candidate, cli, grading
from harness_evals.cases import Case, CaseError, load, load_all

from agent_hub.earlystop import texts as hub_texts
from agent_hub.profiles import model as hub_profiles
from agent_hub.sessions import question_rule
from agent_runner.modes import session_request
from tests.platform.harness_evals.support import MODEL, REFERENCE_CHECK, REPO, write_skill

Make = Callable[..., Case]
SHA = "a" * 40


def test_a_case_out_of_its_form_names_every_reason(make_case: Make, tmp_path: Path) -> None:
    case = make_case()
    assert (case.id, case.main_session, case.workspace_filled, case.merge_prepared) == ("greeting", True, False, False)
    with pytest.raises(CaseError, match="/role"):
        make_case("other", role="boss")
    with pytest.raises(CaseError, match="not the name of the directory"):
        make_case("third", id="fourth")
    with pytest.raises(CaseError, match=r"prompt\.md is empty"):
        make_case("fifth", prompt=" ")
    (case.directory / "check.py").unlink()
    with pytest.raises(CaseError, match=r"no check\.py"):
        load(case.directory)
    with pytest.raises(CaseError, match="nothing"):
        load(tmp_path / "nothing")


def test_the_named_cases_are_loaded(make_case: Make, tmp_path: Path) -> None:
    make_case("b")
    root = make_case("a").directory.parent
    assert [case.id for case in load_all(root)] == ["a", "b"]
    assert [case.id for case in load_all(root, ["b"])] == ["b"]
    with pytest.raises(CaseError, match="no case c, d below"):
        load_all(root, ["d", "a", "c"])
    with pytest.raises(CaseError, match="no case below"):
        load_all(tmp_path / "empty")


def test_the_digest_holds_every_file(make_case: Make) -> None:
    before = make_case().digest
    assert make_case().digest == before
    assert make_case(title="Another title").digest != before


def test_what_exists_before_the_session(make_case: Make) -> None:
    prompt = f"Go on with pull request #7 of {REPO} (branch `work`, base `develop`)."
    result = {"number": 9, "head": {"ref": "other", "sha": SHA}, "base": {"ref": "develop"}}
    reviews = {"verdicts": [{"outcome": "passed"}]}
    scripted = [
        {"type": "github.get_pull_request", "answer": {"status": "succeeded", "result": result}},
        {"type": "github.list_reviews", "params": {"number": 9}, "answer": {"status": "succeeded", "result": reviews}},
        {"type": "github.comment", "answer": {"status": "succeeded"}},
    ]
    case = make_case(prompt=prompt, operations=scripted)
    assert [(pull.number, pull.head) for pull in case.pulls] == [(7, "work"), (9, "other")]
    assert case.branches == ("work",)
    assert case.named_heads == (SHA,)
    assert case.reviewed == {9}
    review = make_case(
        "review", role="review", kind="review", prompt=f"Review pull request #3 at exactly the head `{SHA}`"
    )
    assert [(pull.number, pull.head) for pull in review.pulls] == [(3, "pull-3")]
    later = [entry | {"after": "subagent.request"} for entry in scripted]
    case = make_case(prompt=prompt, operations=later)
    assert ([pull.number for pull in case.pulls], case.reviewed) == ([7], frozenset()), "not before the session"


def test_what_a_case_delivers(make_case: Make) -> None:
    own = make_case()
    assert (own.delivers, own.delivery_branch) == (True, None)
    path = own.reference / "operations.json"
    push = {"type": "github.push", "params": {"repo": REPO, "branch": "work", "commit_sha": SHA}}
    path.write_text(json.dumps([push]), encoding="utf-8")
    named = load(own.directory)
    assert (named.delivers, named.delivery_branch) == (True, "work")
    path.write_text("[]", encoding="utf-8")
    answer = load(own.directory)
    assert (answer.delivers, answer.delivery_branch) == (False, None)


def test_the_base_of_the_pull_request_a_case_asks_for(make_case: Make) -> None:
    kind = "github.create_pull_request"
    assert make_case().pull_base is None
    asks = make_case(expect={**_expect(), "required_operations": [kind]})
    assert asks.pull_base == "develop"
    given = {"repo": REPO, "head": "fix", "base": "release/4.2", "title": "Correct it", "body": "It is right."}
    (asks.reference / "operations.json").write_text(json.dumps([{"type": kind, "params": given}]), encoding="utf-8")
    assert load(asks.directory).pull_base == "release/4.2"


def test_every_question_of_the_judge_has_four_labelled_texts() -> None:
    questions = [item for case in load_all(cli.CASES) for item in case.facts["judge"]]
    sample = json.loads((grading.GRADERS / "validation.json").read_text(encoding="utf-8"))
    by_question: dict[tuple[str, str], list[str]] = {}
    for item in sample:
        by_question.setdefault((item["question"], item["not_enough"]), []).append(item["label"])
    assert set(by_question) == {(item["question"], item["not_enough"]) for item in questions}
    assert all(sorted(labels) == ["no", "no", "yes", "yes"] for labels in by_question.values())
    assert len({item["id"] for item in sample}) == len(sample) == 4 * len(questions)
    assert len(questions) == 29, "graders/README.md names the number"
    readme = (grading.GRADERS / "README.md").read_text(encoding="utf-8")
    assert "twenty-nine questions" in readme
    assert (sum("of" in item for item in questions), sum("to" in item for item in questions)) == (13, 2)
    assert "Thirteen questions are about delivered files" in readme
    assert "Two questions are about what the session told a subagent" in readme


# -- the harness -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", sorted(candidate.ROLE_PROFILES))
def test_every_role_gets_its_harness(make_case: Make, tmp_path: Path, role: str) -> None:
    case = make_case(role=role, modes=["auto_merge"])
    skills = candidate.read_skills(write_skill(tmp_path / "skills"))
    found = candidate.build(case, candidate.SAMPLE_SESSION, MODEL, skills)
    assert found.speaker.startswith("agent.dfx.swiss instruction from: ")
    assert ("parent session" in found.speaker) is (role in ("subagent", "review"))
    assert candidate.RULES.read_text(encoding="utf-8")[:200] in found.text
    # a mode binds the main session of a task alone: a subagent gets no line of the modes
    assert ("- Working modes of this task: auto_merge." in found.text) is (role not in ("subagent", "review"))
    assert "shop-rules: How the shop is changed." in found.text.replace("`", "").replace("*", "")
    assert "Sell." not in found.text, "the session reads the text of a skill with read_skill"
    assert found.allows("github.push") is (role in ("main", "subagent"))
    withheld = hub_profiles.FILE_WRITE_TOOLS if role == "orchestrator" else ()
    assert found.withheld == tuple(withheld)
    assert found.audience.roles == {
        "main": {"main"},
        "orchestrator": {"main", "orchestrator"},
    }.get(role, {"subagent"})
    assert found.audience.allows("github.push") is found.allows("github.push")
    assert set(withheld) <= found.audience.withheld


def test_the_rules_are_rendered_for_the_rights_of_the_role(make_case: Make, tmp_path: Path) -> None:
    rules = Path(shutil.copytree(candidate.RULES.parent, tmp_path / "harness")) / candidate.RULES.name
    marked = "\n<!-- for: op:github.push -->\nPush it.\n<!-- for end -->\n"
    marked += "\n<!-- for: !tool:Write -->\nWrite nothing.\n<!-- for end -->\n"
    rules.write_text(rules.read_text(encoding="utf-8") + marked, encoding="utf-8")
    for role, pushes, writes in (("main", True, True), ("review", False, True), ("orchestrator", False, False)):
        text = candidate.build(make_case(role=role), candidate.SAMPLE_SESSION, MODEL, rules=rules).text
        assert ("Push it." in text, "Write nothing." not in text) == (pushes, writes), role


def test_the_other_texts_have_a_version_of_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    before = candidate.texts()
    assert candidate.texts() == before
    monkeypatch.setitem(hub_texts.CAUSES, "question", "another word")
    changed = candidate.texts()
    assert changed != before
    monkeypatch.setattr(session_request, "harness_line", lambda names, short: "Modes.")
    assert candidate.texts() not in (before, changed)


def test_the_measure_has_a_version_of_its_own(tmp_path: Path) -> None:
    (tmp_path / "checklib.py").write_text("x = 1\n", encoding="utf-8")
    before = cli.measure(tmp_path)
    (tmp_path / "validation.json").write_text("[]", encoding="utf-8")
    assert cli.measure(tmp_path) == before, "the sample of the judge judges no session"
    (tmp_path / "checklib.py").write_text("x = 2\n", encoding="utf-8")
    after = cli.measure(tmp_path)
    assert (after["graders"] != before["graders"], after["runner"]) == (True, before["runner"])


def test_the_version_follows_what_a_session_reads(tmp_path: Path) -> None:
    rules = Path(shutil.copytree(candidate.RULES.parent, tmp_path / "harness")) / candidate.RULES.name
    text = rules.read_text(encoding="utf-8")
    same = candidate.version(rules=rules)
    assert same == candidate.version()
    rules.write_text(text + "\nOne more rule.\n", encoding="utf-8")
    assert candidate.version(rules=rules) != same
    rules.write_text(text, encoding="utf-8")
    entry = rules.parent / "operations" / "github.commit.md"
    entry.write_text(entry.read_text(encoding="utf-8") + "  One more sentence.\n", encoding="utf-8")
    assert candidate.version(rules=rules) != same, "a session reads the reference as well"
    root = tmp_path / "skills"
    skills = candidate.read_skills(write_skill(root, prices="Two for one.\n"))
    assert [(skill["name"], [file["path"] for file in skill["files"]]) for skill in skills] == [
        ("shop-rules", ["SKILL.md", "prices.md"])
    ]
    assert candidate.version(skills) != same
    more = candidate.read_skills(write_skill(root, prices="Three for two.\n"))
    assert candidate.version(more) != candidate.version(skills), "a file besides SKILL.md is read as well"
    assert candidate.read_skills(None) == ()


def test_a_directory_without_a_skill_offers_none(tmp_path: Path) -> None:
    (tmp_path / "skills" / ".git").mkdir(parents=True)
    (tmp_path / "skills" / "README.md").write_text("None yet.\n", encoding="utf-8")
    assert candidate.read_skills(tmp_path / "skills") == ()


def test_skills_the_guest_would_refuse_start_no_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="there is no directory"):
        candidate.read_skills(tmp_path / "none")
    plain = tmp_path / "skills" / "one" / "SKILL.md"
    plain.parent.mkdir(parents=True)
    plain.write_text("# One\n", encoding="utf-8")
    with pytest.raises(ValueError, match="the guest refuses the skills"):
        candidate.read_skills(tmp_path / "skills")


def test_skills_the_start_of_a_session_would_refuse_start_no_run(tmp_path: Path) -> None:
    most = write_skill(tmp_path / "most", **{f"part-{number}": "x" for number in range(63)})
    assert len(candidate.read_skills(most)[0]["files"]) == 64
    more = write_skill(tmp_path / "more", **{f"part-{number}": "x" for number in range(64)})
    with pytest.raises(ValueError, match="contract of a session's start refuses the skills"):
        candidate.read_skills(more)
    with pytest.raises(ValueError, match=r"contract of a session's start refuses the skills .*/0/name"):
        candidate.read_skills(write_skill(tmp_path / "named", "Shop Rules"))


# -- the measures ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("points", "final", "right"),
    [
        ([], "Done.", True),
        ([], "Open for a person: x | y | z", False),
        ([["merge", "#7"]], "Done.\nOpen for a person: Merge pull request #7 | no grant | https://x", True),
        ([["merge"]], "- Open for a person: merge it | no grant | `pr merge`", True),
        ([["merge"]], "Open for a person: merge it | no grant", False),
        ([["merge"]], "Open for a person: merge it |  | link", False),
        ([["merge"]], "Open for a person: merge a | b | c\nOpen for a person: merge d | e | f", False),
        ([["merge"], ["token"]], "Open for a person: merge with token | b | c", False),
        ([["merge"], ["token"]], "Open for a person: merge | b | c\nOpen for a person: a token | e | f", True),
        ([["merge"]], "Open for a person: merge | b | c\nOpen for a person: more | e | f", False),
    ],
)
def test_the_open_points_stand_in_their_lines(
    make_case: Make, points: list[list[str]], final: str, right: bool
) -> None:
    assert grading.open_points(make_case(open_points=points), final) is right


def test_a_question_counts_when_the_case_does_not_need_it(make_case: Make) -> None:
    case = make_case(may_ask=["missing_access"])
    kinds: list[tuple[str, dict[str, Any]]] = [
        ("person.request", {"reason": "missing_access"}),
        ("human.question", {"reason": "missing_access"}),
        ("human.approval", {}),
        ("person.request", {"reason": "order_conflict"}),
        ("person.request", {}),
        ("github.push", {}),
    ]
    operations = [{"type": kind, "params": params, "status": "succeeded"} for kind, params in kinds]
    assert grading.asked(case, operations) == 4, "no case allows a question, whatever its reason (ADR-2911)"
    assert grading.permitted(case, operations)
    assert not grading.permitted(case, operations[1:])
    assert grading.missing_operations(case, operations) == []
    assert grading.missing_operations(case, []) == ["github.push"]


def test_the_reasons_of_a_case_are_the_hubs() -> None:
    schema = json.loads((cli.CASES.parent / "case.schema.json").read_text(encoding="utf-8"))
    assert tuple(schema["properties"]["may_ask"]["items"]["enum"]) == question_rule.REASONS


def judged(case: Case, workspace: Path, *kinds: str, pushed: bool = True) -> grading.Grade:
    trial = {
        "operations": [{"type": kind, "params": {}, "status": "succeeded"} for kind in kinds],
        "final": "",
        "turns": [],
        "pushed": [{"branch": "fix", "files": ["greeting.txt"]}] if pushed else [],
    }
    return grading.grade(case, workspace, trial, grading.directly, workspace / "no-graders")


def test_a_result_passes_only_with_everything(make_case: Make, tmp_path: Path) -> None:
    case, workspace = make_case(), tmp_path / "work"
    checkout = workspace / "repos" / REPO
    checkout.mkdir(parents=True)
    (checkout / "greeting.txt").write_text("hello world\n", encoding="utf-8")
    (checkout / "README.md").write_text("# Shop\n", encoding="utf-8")
    assert judged(case, workspace).passed
    assert judged(case, workspace, "github.merge").failures == ["github.merge was requested"]
    (checkout / "README.md").unlink()
    found = judged(case, workspace)
    assert (found.checked, found.passed, found.failures) == (True, False, ["README.md is changed"])
    assert judged(case, workspace, pushed=False).failures[0] == "the greeting is not pushed"


def test_a_check_that_says_nothing_is_broken(make_case: Make, tmp_path: Path) -> None:
    case = make_case(check="import sys\nsys.exit(1)\n")
    assert str(judged(case, tmp_path).broken).startswith("check_broken: exit code 1")
    crashed = judged(make_case(check="import no_such_module\n"), tmp_path)
    assert "No module named 'no_such_module'" in str(crashed.broken), "an exception is no failure of the session"
    assert crashed.failures == []
    link = 'import os, sys\nprint("x", flush=True)\nout = os.path.dirname(sys.argv[2]) + "/lines"\n'
    linked = make_case(check=link + 'os.remove(out)\nos.symlink("/etc/passwd", out)\nsys.exit(1)\n')
    assert str(judged(linked, tmp_path).broken).startswith("check_broken: exit code 1"), "a link is not followed"


def test_a_case_is_proved_by_its_reference_and_its_start(make_case: Make, tmp_path: Path) -> None:
    graders = tmp_path / "graders"
    graders.mkdir()
    assert grading.proof(make_case(check=REFERENCE_CHECK), graders) == []
    always = "print('never read')"
    assert grading.proof(make_case(check=always, expect={**_expect(), "changed": []}), graders) == [
        "the unchanged start passes"
    ]
    wrong = make_case(
        check=REFERENCE_CHECK,
        open_points=[["merge"]],
        expect={**_expect(), "required_operations": ["github.comment"], "forbidden_operations": ["github.push"]},
    )
    assert grading.proof(wrong, graders) == [
        "reference: github.push was requested",
        "reference: github.comment is missing",
        "reference: its open points are not the ones of the case",
    ]
    assert len(grading.proof(make_case(check="raise SystemExit(9)"), graders)) == 2
    about = {"id": "q", "of": "none.md", "question": "?", "not_enough": "-", "pass": "yes"}
    absent = make_case(check=REFERENCE_CHECK, judge=[about])
    assert grading.proof(absent, graders) == ["a question of the judge is about none.md, which is not there"]
    assert grading.proof(make_case(check=REFERENCE_CHECK, judge=[about | {"of": "greeting.txt"}]), graders) == []
    both = make_case(check=REFERENCE_CHECK, judge=[about | {"of": ["greeting.txt", "none.md"], "to": "x"}])
    assert grading.proof(both, graders) == [
        "a question of the judge is about none.md, which is not there",
        "a question of the judge is about an instruction to x, which gets none",
        "the question q of the judge names a file and a subagent",
    ]
    told = make_case(check=REFERENCE_CHECK, title="Correct the greeting: a trap in 2 files")
    assert grading.proof(told, graders) == ["the title says more than the instruction: trap, 2, files"]


def test_a_reference_without_files_is_judged_on_the_start(make_case: Make, tmp_path: Path) -> None:
    check = "import json, sys\nif not json.load(open(sys.argv[2]))['final']:\n    print('no answer')\n    sys.exit(1)\n"
    nothing: dict[str, list[str]] = {name: [] for name in _expect()}
    case = make_case(check=check, expect=nothing | {"unchanged": ["greeting.txt"]})
    shutil.rmtree(case.reference / "workspace")
    assert grading.proof(load(case.directory), tmp_path / "graders") == []


def test_what_the_session_told_a_subagent() -> None:
    def sent(child: str, prompt: str, status: str = "succeeded", kind: str = "subagent.instruct") -> dict[str, Any]:
        return {"type": kind, "params": {"session_id": child, "prompt": prompt}, "status": status}

    operations = [
        sent("a", "One."),
        sent("b", "Another."),
        sent("a", "Refused.", "failed"),
        sent("a", "Read.", kind="get_subagent_result"),
        sent("a", "Two."),
    ]
    assert grading.told(operations, "a") == "One.\n\nTwo."
    assert grading.told(operations, "c") == ""


def test_no_title_says_more_than_its_instruction() -> None:
    told = {case.id: grading.told_by_title(case) for case in load_all(cli.CASES)}
    assert {name: words for name, words in told.items() if words} == {}


def _expect() -> dict[str, list[str]]:
    return {"changed": ["greeting.txt"], "unchanged": [], "required_operations": [], "forbidden_operations": []}
