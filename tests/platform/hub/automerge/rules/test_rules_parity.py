"""Parity of the hub's rules of auto-merge (`agent_hub.automerge.rules`, ADR-1316 P5) with the device's originals
(`agent_runner.github.automerge`, `agent_runner.github.merge`, `agent_runner.reviews.criteria`), as ADR-1137 section 5
does for `pulls.a38_reviews`: every rule gets the same inputs - each combination of the forms GitHub answers - and must
give the same answer. The originals go with the device's read of the facts (this pull request deletes them); the
tests that pin the hub's rules on their own stay (`test_rules.py`)."""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any

import pytest

from agent_hub.automerge.rules import checks, methods, paths, reviews
from agent_runner.github import merge as device_merge
from agent_runner.reviews import criteria as device_criteria
from tests.platform.hub.automerge.rules import device_original as device

STATES = (("completed", "success"), ("completed", "failure"), ("completed", "skipped"), ("completed", "neutral"),
          ("completed", "cancelled"), ("in_progress", None), ("queued", None))  # fmt: skip
NAMES = ("lint", "test / unit", "nothing to run", "build / nothing to run", "matrix ${{ os }}", "agent/approval", "e2e")
SUITES = (None, 7, 8)
STATUS_STATES = ("success", "pending", "failure", "error")
CONTEXTS = ("agent/migrations", "A38 / report (develop)", "lint", "ci/other")


def runs() -> list[dict[str, Any]]:
    return [
        {"name": name, "status": status, "conclusion": conclusion, "suite": suite}
        for name, (status, conclusion), suite in itertools.product(NAMES, STATES, SUITES)
    ]


def statuses() -> list[dict[str, Any]]:
    return [{"context": context, "state": state} for context, state in itertools.product(CONTEXTS, STATUS_STATES)]


RUNS, STATUSES = runs(), statuses()
SMALL_RUN_SETS: list[list[Any]] = (
    [[]] + [[run] for run in RUNS] + [list(pair) for pair in itertools.combinations(RUNS[::9], 2)]
)
SMALL_STATUS_SETS: list[list[Any]] = (
    [[]] + [[status] for status in STATUSES] + [list(p) for p in itertools.combinations(STATUSES, 2)]
)
VERDICTS = frozenset({"agent/approval", "A38 / report (develop)", "agent/migrations"})


def test_run_and_status_states_agree() -> None:
    for run in RUNS:
        assert checks.run_state(run) == device.run_state(run), run
        assert checks.placeholder(run) == device.placeholder(run), run
        for ignored in (frozenset(), frozenset({7}), frozenset({7, 8})):
            assert checks.documented_skip(run, ignored) == device.documented_skip(run, ignored), (run, ignored)
    for status in STATUSES:
        assert checks.status_state(status) == device.status_state(status), status


@pytest.mark.parametrize("ignored", [frozenset(), frozenset({7})])
def test_the_states_of_the_lists_agree(ignored: frozenset[int]) -> None:
    for found_runs in SMALL_RUN_SETS:
        for found_statuses in SMALL_STATUS_SETS[::3]:
            assert checks.ran_state(found_runs, found_statuses, VERDICTS, ignored) == device.ran_state(
                found_runs, found_statuses, VERDICTS, ignored
            )
            assert checks.checks_state(found_runs, found_statuses) == device_merge.checks_state(
                found_runs, found_statuses
            )
            names = ("lint", "e2e")
            assert checks.named_state(names, found_runs, found_statuses) == device.named_state(
                names, found_runs, found_statuses
            )
            assert checks.named_state((), found_runs, found_statuses) == "none"
            assert checks.required_state(("test", "lint"), found_runs, found_statuses) == device.required_state(
                ("test", "lint"), found_runs, found_statuses
            )
            lists = (found_runs, found_statuses)
            assert checks.red_checks(*lists, device.own_verdicts("develop")) == device.red_checks(lists, "develop")


def test_check_names_match_alike() -> None:
    for name, required in itertools.product((*NAMES, "testing", 5, None), ("test", "lint", "build")):
        assert checks.check_matches(name, required) == device.check_matches(name, required)


def test_workflows_and_their_newest_run_agree() -> None:
    paths_ = (".github/workflows/a.yml", ".github/workflows/b.yml")
    workflow_runs = [
        {"path": path, "status": status, "conclusion": conclusion, "order": (f"2026-12-1{index % 3}", index)}
        for index, (path, (status, conclusion)) in enumerate(itertools.product(paths_, STATES))
    ]
    for size in range(4):
        for chosen in itertools.combinations(workflow_runs, size):
            assert checks.workflows_state(paths_, list(chosen)) == device.workflows_state(paths_, list(chosen))
    for state, required in itertools.product(("none", "success", "pending", "failure"), repeat=2):
        assert checks.checks_with(state, required) == device.checks_with(state, required)


def test_the_lifecycle_requires_alike() -> None:
    lifecycle = {
        "required_workflows": [".github/workflows/check.yml"],
        "conditional_workflows": [
            {"workflow": ".github/workflows/web.yml", "base_branches": ["develop"], "labels_any": []},
            {"workflow": ".github/workflows/heavy.yml", "base_branches": [], "labels_any": ["heavy"]},
        ],
        "required_checks": {".github/workflows/check.yml": ["check"], ".github/workflows/web.yml": ["web / lint"]},
    }
    for config in ({}, {"lifecycle": "x"}, {"lifecycle": lifecycle}):
        for base, labels in itertools.product(("develop", "main"), (frozenset(), frozenset({"heavy"}))):
            assert checks.required_lifecycle(config, base, labels) == device.required_lifecycle(config, base, labels)


PATTERNS = ("*.md", "docs/**", "src/agent_hub/automerge/**", ".github/workflows/**", "/tests/", "a?c", "**/x.py")
PATHS = ("README.md", "docs/a/b.md", "src/agent_hub/automerge/store.py", ".github/workflows/ci.yml", "tests/a.py",
         "abc", "a/b/x.py", "src/agent_hub/automerge.py", "")  # fmt: skip


def test_globs_match_alike() -> None:
    for pattern in (*PATTERNS, "/", "**", "*"):
        for path in PATHS:
            assert paths.matches((path,), (pattern,)) == device.matches((path,), (pattern,)), (pattern, path)


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"schema": "auto-merge/v1", "classes": {"markdown": {"paths": ["**/*.md"]}}}),
        json.dumps(
            {"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["tests/**"], "except": ["tests/x/**"]}}}
        ),
        json.dumps({"schema": "auto-merge/v1", "classes": {"markdown": {"paths": ["**"]}, "tests": {"paths": ["**"]}}}),
        json.dumps({"schema": "auto-merge/v1"}),
        json.dumps({"schema": "auto-merge/v2"}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"other": {"paths": ["a"]}}}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": []}}}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a", "a"]}}}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["ä"]}}}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["a"], "extra": 1}}}),
        json.dumps({"schema": "auto-merge/v1", "classes": {"tests": "x"}}),
        json.dumps({"schema": "auto-merge/v1", "classes": []}),
        json.dumps([]),
    ],
)
def test_classes_parse_and_decide_alike(text: str) -> None:
    try:
        expected: Any = device.parse_classes(text)
    except ValueError as error:
        with pytest.raises(ValueError, match=str(error)):
            paths.parse_classes(text)
        return
    found = paths.parse_classes(text)
    assert {name: (entry.paths, entry.except_) for name, entry in found.items()} == {
        name: (entry.paths, entry.except_) for name, entry in expected.items()
    }
    for changed in (None, [], ["README.md"], ["tests/a.py"], ["tests/x/a.py"], ["README.md", "tests/a.py"]):
        assert paths.change_class(changed, found) == device.change_class(changed, expected), changed


REVIEW_FORMS: list[Any] = [
    {"id": 1, "user": {"login": "dev-one"}, "state": "APPROVED", "commit_id": "a" * 40,
     "submitted_at": "2026-12-15T10:00:00Z"},
    {"id": 2, "user": {"login": "dev-two"}, "state": "CHANGES_REQUESTED", "commit_id": "a" * 40},
    {"id": 3, "user": None, "state": "COMMENTED", "commit_id": None},
    {"id": 4, "user": {"login": "bot[bot]"}, "state": "DISMISSED", "commit_id": "b" * 64},
    {"id": 5, "user": {"login": "dev-one"}, "state": "approved", "commit_id": "a" * 40},
    {"id": 6, "user": "dev", "state": "APPROVED"},
    {"id": 7, "user": {"login": "bad login"}, "state": "APPROVED"},
    {"id": 8, "user": {"login": "dev-one"}, "state": "APPROVED", "commit_id": "A" * 40},
    {"id": 9, "user": {"login": "dev-one"}, "state": "APPROVED", "submitted_at": "yesterday"},
    {"id": True, "state": "APPROVED"},
    {"id": 0, "state": "APPROVED"},
    {"state": "APPROVED"},
    "not a review",
]  # fmt: skip


def test_reviews_read_and_decide_alike() -> None:
    found = [reviews.review_of(raw) for raw in REVIEW_FORMS]
    expected = [None if (entry := device_merge._review(raw)) is None else entry[1] for raw in REVIEW_FORMS]
    assert found == expected
    kept = [review for review in found if review is not None]
    for size in range(len(kept) + 1):
        for chosen in itertools.permutations(kept, min(size, 3)):
            assert reviews.changes_requested(chosen) == device.changes_requested(chosen)
            for head in ("a" * 40, "b" * 64):
                assert reviews.approvals_of(chosen, head) == device_criteria.approvals_of(chosen, head)


REPOSITORIES: list[Any] = [
    {},
    {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": True},
    {"allow_merge_commit": False, "allow_squash_merge": True},
    {"allow_merge_commit": False, "allow_squash_merge": False, "allow_rebase_merge": False},
    {"allow_merge_commit": "yes"},
    [],
]
RULES: list[Any] = [
    [],
    [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}],
    [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge", "squash"]}}, {"type": "deletion"}],
    [{"type": "pull_request", "parameters": {}}],
    [{"type": "pull_request", "parameters": None}],
    [{"type": "pull_request", "parameters": {"allowed_merge_methods": "squash"}}],
    [{"type": "pull_request", "parameters": "x"}],
    ["not a rule"],
    {"not": "a list"},
]


class _Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Client:
    """The two answers of `merge_methods` for the device's reader."""

    def __init__(self, repository: Any, rules: Any) -> None:
        self.answers = {"/repos/o/r": repository, "/repos/o/r/rules/branches/develop": rules}

    async def request(self, method: str, path: str, **_: Any) -> _Answer:
        return _Answer(self.answers[path])


@pytest.mark.parametrize(("repository", "rules"), list(itertools.product(REPOSITORIES, RULES)))
def test_merge_methods_agree(repository: Any, rules: Any) -> None:
    client: Any = _Client(repository, rules)
    expected = asyncio.run(device.merge_methods(client, "o/r", "develop"))
    try:
        found = methods.allowed(repository, rules)
    except ValueError:
        found = []
    assert found == expected
