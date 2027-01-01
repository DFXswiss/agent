"""U-HUB-mergepolicy (ADR-1688): the inputs of the merge assessment the hub's reader keeps beside auto-merge's facts -
the trusted profile and the state of the checks the rulesets of the base require, such as `release gate` of `main`
(which closes ADR-1658 D-6) - read through a fake of the reader's GitHub read, every answer form included.

Red on the old state: the hub's facts carried no state of the checks a base's rulesets require.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_hub.automerge.hubfacts import Built, Checked
from agent_hub.automerge.rules.guard_config import load_pr_guard_config
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import inputs
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.mergepolicy.corpus import CONFIGS

REPO = "DFXswiss/agent"
HEAD = "a" * 40
GATED = ("main",)
"""The bases whose releases wait for their gate by the setting, as the reader passes them."""
GATE_RULES = [
    {"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge"]}},
    {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "release gate"}]}},
]
CONFIG = {
    "schema": "pr-guard/v1",
    "a38": {"default": "enforce", "enforce": ["develop"], "exclude": ["staging", "main"]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [".github/workflows/platform-pr-check.yml"],
        "ignored_workflows": [],
    },
}


class FakeRead:
    """The reader's `GitHubRead`: answers by path; an exception value is raised."""

    def __init__(self, answers: dict[str, Any], files: dict[tuple[str, str], Any] | None = None) -> None:
        self.answers = answers
        self.files: dict[tuple[str, str], Any] = files or {}

    async def get(self, path: str, params: Any = None) -> Any:
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> list[Any]:
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer
        return list(answer)

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        answer = self.files.get((path, ref))
        if isinstance(answer, Exception):
            raise answer
        return None if answer is None else str(answer)


ACTIONS = {"id": 15368, "slug": "github-actions"}
"""The App of a check run as GitHub names it; a run without one proves nothing (`display.apart`)."""


def _answers(*, rules: Any = GATE_RULES, runs: Any = (), statuses: Any = (), repo: Any = None) -> dict[str, Any]:
    return {
        f"/repos/{REPO}": {"default_branch": "develop"} if repo is None else repo,
        f"/repos/{REPO}/rules/branches/main": rules,
        f"/repos/{REPO}/commits/{HEAD}/check-runs": list(runs),
        f"/repos/{REPO}/commits/{HEAD}/status": {"statuses": list(statuses), "total_count": len(statuses)},
    }


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_enabled_follows_the_executor_switch() -> None:
    assert inputs.enabled(Switches("dev", frozenset({MERGE_EXECUTOR})))
    assert not inputs.enabled(Switches("prd"))
    assert not inputs.enabled(None)


def test_config_subset_keeps_only_what_the_profile_reads() -> None:
    assert inputs.config_subset({}) == {}
    assert inputs.config_subset(CONFIG) == {
        "a38": {"exclude": ["staging", "main"]},
        "lifecycle": {
            "enabled": True,
            "auto_ready": True,
            "required_workflows": [".github/workflows/platform-pr-check.yml"],
        },
    }
    odd = {"a38": "x", "lifecycle": {"required_workflows": "x"}}
    assert inputs.config_subset(odd) == {
        "a38": {"exclude": []},
        "lifecycle": {"enabled": False, "auto_ready": False, "required_workflows": []},
    }
    assert inputs.config_subset({"a38": {"exclude": ["main"]}}) == {"a38": {"exclude": ["main"]}}


def test_config_subset_keeps_the_light_workflows_where_the_file_names_them() -> None:
    """The hub's own start of the light checks while the review records decide reads them (`prflow.dispatch`, #2441);
    a file without the key keeps the subset as before."""
    light = [".github/workflows/wallet-api-ci.yml"]
    lifecycle = {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [".github/workflows/platform-pr-check.yml"],
        "ignored_workflows": [],
        "light_workflows": light,
    }
    named = {**CONFIG, "lifecycle": lifecycle}
    assert inputs.config_subset(named)["lifecycle"] == {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [".github/workflows/platform-pr-check.yml"],
        "light_workflows": light,
    }
    assert "light_workflows" not in inputs.config_subset(CONFIG)["lifecycle"]


def test_config_subset_keeps_the_conditional_workflows_where_the_file_names_one() -> None:
    """The start of the light checks reads them from facts of an earlier head (`prflow.start`)."""
    conditional = [{"workflow": ".github/workflows/web.yml", "base_branches": ["develop"], "labels_any": ["web"]}]
    named = {"lifecycle": {**CONFIG["lifecycle"], "conditional_workflows": conditional}}  # type: ignore[dict-item]
    assert inputs.config_subset(named)["lifecycle"]["conditional_workflows"] == conditional
    absent: dict[str, Any]
    for absent in ({}, {"conditional_workflows": []}):
        lifecycle: dict[str, Any] = {**CONFIG["lifecycle"], **absent}  # type: ignore[dict-item]
        assert "conditional_workflows" not in inputs.config_subset({"lifecycle": lifecycle})["lifecycle"]


def test_required_contexts_of_every_rule() -> None:
    rules = [
        *GATE_RULES,
        {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "check"}]}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "release gate"}]}},
    ]
    assert inputs.required_contexts(rules) == ("check", "release gate")
    assert inputs.required_contexts([]) == ()


@pytest.mark.parametrize(
    "rules",
    [
        {"not": "a list"},
        ["not an object"],
        [{"type": "required_status_checks", "parameters": "x"}],
        [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": ""}]}}],
        [{"type": "required_status_checks", "parameters": {"required_status_checks": ["x"]}}],
    ],
)
def test_required_contexts_refuse_an_answer_out_of_form(rules: Any) -> None:
    with pytest.raises(ValueError, match="out of form"):
        inputs.required_contexts(rules)


@pytest.mark.parametrize(
    ("runs", "statuses", "state"),
    [
        ([], [], "missing"),
        ([{"name": "release gate", "status": "completed", "conclusion": "success", "id": 1}], [], "success"),
        ([{"name": "release gate", "status": "in_progress", "conclusion": None, "id": 1}], [], "pending"),
        ([{"name": "release gate", "status": "completed", "conclusion": "skipped", "id": 1}], [], "failure"),
        (
            [
                {"name": "release gate", "status": "completed", "conclusion": "failure", "id": 1},
                {"name": "release gate", "status": "completed", "conclusion": "success", "id": 2},
            ],
            [],
            "success",
        ),
        ([], [{"context": "release gate", "state": "success"}], "success"),
        ([], [{"context": "release gate", "state": "pending"}], "pending"),
        ([], [{"context": "release gate", "state": "error"}], "failure"),
        ([], [{"context": "other", "state": "success"}], "missing"),
    ],
)
def test_gate_state_of_one_context(runs: Any, statuses: Any, state: str) -> None:
    assert inputs.gate_state(("release gate",), runs, statuses) == state


@pytest.mark.parametrize("ident", [None, 2**63])
@pytest.mark.parametrize(
    ("unnamed", "named", "state"),
    [
        (("completed", "failure"), "success", "failure"),
        (("in_progress", None), "success", "pending"),
        (("completed", "success"), "failure", "failure"),
        (("completed", "success"), "success", "success"),
    ],
)
def test_a_run_without_an_id_neither_hides_another_one_nor_is_hidden(
    unnamed: tuple[str, str | None], named: str, state: str, ident: int | None
) -> None:
    """Red before for the first two without an ID: it sorted as the oldest, so a newer green one hid it; and for the
    third with `2**63`, which is no ID (`checks.github_id`): it sorted as the newest and hid the failed one."""
    odd = {"name": "check", "status": unnamed[0], "conclusion": unnamed[1], "id": ident}
    runs: list[dict[str, Any]] = [odd, {"name": "check", "status": "completed", "conclusion": named, "id": 2}]
    for listed in (runs, runs[::-1]):
        assert inputs.gate_state(("check",), listed, []) == state


def test_gate_state_takes_the_worst_and_none_without_a_context() -> None:
    assert inputs.gate_state((), [], []) == "none"
    statuses = [{"context": "a", "state": "success"}, {"context": "b", "state": "pending"}]
    assert inputs.gate_state(("a", "b"), [], statuses) == "pending"
    assert inputs.gate_state(("a", "b", "c"), [], statuses) == "missing"
    assert inputs.gate_state(("a", "b"), [], [*statuses, {"context": "a", "state": "x"}]) == "pending"
    failed = [{"context": "a", "state": "failure"}, {"context": "b", "state": "success"}]
    assert inputs.gate_state(("a", "b", "c"), [], failed) == "failure"


def _gate(read: FakeRead, gated: tuple[str, ...] = GATED) -> str | None:
    found: str | None = _run(inputs.release_gate(read, REPO, "main", HEAD, gated=gated))
    return found


def test_release_gate_reads_the_rules_and_the_checks_of_the_head() -> None:
    statuses = [{"context": "release gate", "state": "success"}]
    assert _gate(FakeRead(_answers(statuses=statuses))) == "success"
    assert _gate(FakeRead(_answers())) == "missing"
    assert _gate(FakeRead(_answers(rules=[], statuses=statuses))) == "success"
    rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "check"}]}}]
    runs = [{"name": "check", "status": "completed", "conclusion": "success", "id": 7, "app": ACTIONS}]
    required = FakeRead(_answers(rules=rules, runs=runs, statuses=statuses))
    assert _gate(required) == "success"  # another check may be a run alone


@pytest.mark.parametrize(
    ("conclusion", "statuses", "state"),
    [
        ("success", [], "missing"),
        ("failure", [], "failure"),
        ("success", [{"context": "release gate", "state": "pending"}], "pending"),
        ("success", [{"context": "release gate", "state": "success"}], "success"),
    ],
)
def test_a_run_never_stands_in_for_the_status_of_a_release_gate(
    conclusion: str, statuses: list[dict[str, str]], state: str
) -> None:
    """Review 2 of #3446 at 3cb3b097: a green check run named `release gate` alone let a release through. It holds for
    a gate of the organization's setting, also where a ruleset requires the context."""
    runs = [{"name": "release gate", "status": "completed", "conclusion": conclusion, "id": 7, "app": ACTIONS}]
    for rules in ([], GATE_RULES):
        read = FakeRead(_answers(rules=rules, runs=runs, statuses=statuses))
        assert _gate(read) == state


def test_a_named_gate_holds_also_when_the_ruleset_does_not_name_it() -> None:
    """Review 2 of #1688 at d71606b: a ruleset that does not require the gate of `main` of agent (as on 2026-12-18)
    never makes it `none` - without its status on the head the release waits. Only the setting names it: no constant of
    the code holds a release (ADR-1153, amendment of 2026-12-28)."""
    assert _gate(FakeRead(_answers(rules=[]))) == "missing"
    pending = FakeRead(_answers(rules=[], statuses=[{"context": "release gate", "state": "pending"}]))
    assert _gate(pending) == "pending"
    assert _gate(FakeRead(_answers(rules=[])), gated=()) == "none"


@pytest.mark.parametrize(
    ("statuses", "state"),
    [
        ([], "missing"),
        ([{"context": "release gate", "state": "pending"}], "pending"),
        ([{"context": "release gate", "state": "success"}], "success"),
        ([{"context": "release gate / PR CI", "state": "success"}], "missing"),
    ],
)
def test_a_release_of_packages_waits_for_its_gate(statuses: list[dict[str, str]], state: str) -> None:
    """The ruleset of `main` of packages requires no status, so only the organization's setting holds its release
    (`gated`; ADR-1153, amendment of 2026-12-27); the status of one item never counts for the overall one."""
    repo = "DFXswiss/packages"
    checks = {
        f"/repos/{repo}/commits/{HEAD}/check-runs": [],
        f"/repos/{repo}/commits/{HEAD}/status": {"statuses": statuses, "total_count": len(statuses)},
    }
    read = FakeRead({**checks, **{f"/repos/{repo}/rules/branches/{base}": [] for base in ("main", "staging")}})
    assert _run(inputs.release_gate(read, repo, "main", HEAD, gated=("main",))) == state
    assert _run(inputs.release_gate(read, repo, "staging", HEAD, gated=("main",))) == "none"
    assert _run(inputs.release_gate(read, repo, "main", HEAD)) == "none"


def test_a_run_and_a_status_of_one_context_count_the_worse() -> None:
    runs = [{"name": "release gate", "status": "completed", "conclusion": "success", "id": 1}]
    assert inputs.gate_state(("release gate",), runs, [{"context": "release gate", "state": "pending"}]) == "pending"
    assert inputs.gate_state(("release gate",), runs, [{"context": "release gate", "state": "success"}]) == "success"


@pytest.mark.parametrize(
    "answers",
    [
        _answers(rules=GitHubAppError("not_found", 404)),
        _answers(rules={"x": 1}),
        {**_answers(), f"/repos/{REPO}/commits/{HEAD}/check-runs": GitHubAppError("unavailable", 503)},
    ],
)
def test_release_gate_is_unread_when_an_answer_does_not_read(answers: dict[str, Any]) -> None:
    assert _run(inputs.release_gate(FakeRead(answers), REPO, "main", HEAD)) is None


def test_release_gate_reads_every_page_of_the_rules() -> None:
    """Review 1 of #1688 at 73605cd: a required rule after the first page of 100 rules still holds the release, and a
    list GitHub would cut is no answer (`invalid_answer` of `items`), so the gate is not read."""
    rules = [{"type": "pull_request", "parameters": {}}] * 100 + GATE_RULES[1:]
    pages: list[int] = []

    class Paged(FakeRead):
        async def items(
            self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10
        ) -> list[Any]:
            if path.endswith("/rules/branches/main"):
                pages.append(max_pages)
            return await super().items(path, key=key, params=params, max_pages=max_pages)

    assert _run(inputs.release_gate(Paged(_answers(rules=rules)), REPO, "main", HEAD)) == "missing"
    assert pages == [inputs.RULE_PAGES]
    cut = FakeRead(_answers(rules=GitHubAppError("invalid_answer")))
    assert _run(inputs.release_gate(cut, REPO, "main", HEAD)) is None


def test_a_repository_whose_plan_knows_no_rules_requires_no_check() -> None:
    """A private repository on GitHub Free (#3801); the gate of the organization's setting holds all the same."""
    message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
    read = FakeRead(_answers(rules=GitHubAppError("forbidden", 403, message=message)))
    assert _gate(read, ()) == "none"
    assert _gate(read) == "missing"
    assert _gate(FakeRead(_answers(rules=GitHubAppError("forbidden", 403)))) is None


def test_release_gate_raises_a_holding_failure() -> None:
    read = FakeRead(_answers(rules=GitHubAppError("rate_limited", 403)))
    with pytest.raises(GitHubAppError) as raised:
        _run(inputs.release_gate(read, REPO, "main", HEAD))
    assert raised.value.code == "rate_limited"


def _built(base: str = "main") -> Built:
    return Built(HEAD, base, {"open": True}, Checked(True))


def test_with_inputs_keeps_the_profile_and_the_gate_beside_the_facts() -> None:
    statuses = [{"context": "release gate", "state": "success"}]
    text = (CONFIGS / "DFXswiss__agent.json").read_text()
    read = FakeRead(_answers(statuses=statuses), {(".github/pr-guard.json", "develop"): text})
    built = _run(inputs.with_inputs(read, REPO, _built()))
    assert built.facts["open"] is True
    expected = inputs.config_subset(load_pr_guard_config(text))
    assert expected["a38"] == {"exclude": ["staging", "main"]}
    assert built.facts[inputs.KEY] == {"config": expected, "release_gate": "success", "gate_asked": False}
    assert (built.head_sha, built.base_ref) == (HEAD, "main")


def test_with_inputs_without_a_file_keeps_an_empty_config() -> None:
    built = _run(inputs.with_inputs(FakeRead(_answers(rules=[])), REPO, _built(), gated=GATED))
    # the gate of the setting has no status
    assert built.facts[inputs.KEY] == {"config": {}, "release_gate": "missing", "gate_asked": True}


def test_with_inputs_takes_the_gate_of_the_setting() -> None:
    states = [
        _run(inputs.with_inputs(FakeRead(_answers(rules=[])), REPO, _built(), gated=gated)).facts[inputs.KEY]
        for gated in ((), ("main",))
    ]
    assert [(state["release_gate"], state["gate_asked"]) for state in states] == [("none", False), ("missing", True)]


def test_with_inputs_tells_a_missing_check_of_a_ruleset_from_a_gate_nobody_asked_for() -> None:
    """Red before: the facts kept one state of both, so the missing check of the ruleset read as a missing gate."""
    parameters = {"required_status_checks": [{"context": "another gate"}]}
    rules = [{"type": "required_status_checks", "parameters": parameters}]
    kept = [
        _run(inputs.with_inputs(FakeRead(_answers(rules=rules)), REPO, _built(), gated=gated)).facts[inputs.KEY]
        for gated in ((), ("main",), ("develop",))
    ]
    assert [(state["release_gate"], state["gate_asked"]) for state in kept] == [
        ("missing", False),
        ("missing", True),
        ("missing", False),
    ]


@pytest.mark.parametrize(
    ("repo", "files"),
    [
        (GitHubAppError("unavailable", 503), {}),
        ([], {}),
        ({"default_branch": ""}, {}),
        ({"default_branch": "develop"}, {(".github/pr-guard.json", "develop"): "{"}),
        ({"default_branch": "develop"}, {(".github/pr-guard.json", "develop"): GitHubAppError("forbidden", 403)}),
    ],
)
def test_with_inputs_keeps_no_config_when_it_does_not_read(repo: Any, files: dict[tuple[str, str], Any]) -> None:
    built = _run(inputs.with_inputs(FakeRead(_answers(rules=[], repo=repo), files), REPO, _built(), gated=GATED))
    assert built.facts[inputs.KEY] == {"config": None, "release_gate": "missing", "gate_asked": True}


@pytest.mark.parametrize("where", ["repo", "file"])
def test_with_inputs_raises_a_holding_failure(where: str) -> None:
    error = GitHubAppError("throttled", 403)
    repo = error if where == "repo" else None
    files: dict[tuple[str, str], Any] = {(".github/pr-guard.json", "develop"): error} if where == "file" else {}
    with pytest.raises(GitHubAppError):
        _run(inputs.with_inputs(FakeRead(_answers(rules=[], repo=repo), files), REPO, _built()))
