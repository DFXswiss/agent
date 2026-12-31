"""Skipped runs of workflows the base deleted (ADR-695, addendum of 2026-12-31; `hubfacts._left_out`).

DFXswiss/app deleted six canceller workflows and their entries in `lifecycle.ignored_workflows` on 2026-12-31. Branches
from before still start them, and the only job of each is always skipped, so three finished heads stayed held with the
reason `checks`. Red on the old state: `test_a_finished_head_is_not_held_by_the_deleted_cancellers`.

`head` is GitHub as the build reads it (`test_hubfacts_build.Answers`) with every read noted; the last part runs the
real passes of builds (`test_hubfacts_unchanged.Lane`) over a push that deletes the workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.pulls import handoff
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.queue import Key
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge import test_hubfacts_build as built
from tests.platform.hub.automerge import test_hubfacts_requests as requests
from tests.platform.hub.automerge.test_hubfacts_backend import mirror_status, mirrored_with
from tests.platform.hub.automerge.test_hubfacts_build import HEAD, NOW, NUMBER, Rules, pull, rules, run_
from tests.platform.hub.automerge.test_hubfacts_requests import OWNER, Desk, GitHub, stored
from tests.platform.hub.automerge.test_hubfacts_unchanged import NEXT, Lane
from tests.platform.hub.automerge.test_mirrored import DONE, GREEN, Scene, State, flow
from tests.platform.hub.ghmirror import test_checks as mirror
from tests.platform.hub.seeding import storing

__all__ = ["rules", "stored"]

TIP, MOVED = "7" * 40, "8" * 40
DIRECTORY = ".github/workflows/"
PR_YML = f"{DIRECTORY}pr.yml"
CANCELLERS = tuple(
    f"{DIRECTORY}heavy-cancel-{name}.yml"
    for name in ("codeql", "pr-review-bot", "visual", "handbook-check", "full-stack-e2e", "visual-update")
)
"""The workflows DFXswiss/app#2688 and #2705 deleted."""
GONE = CANCELLERS[-1]
LIFECYCLE: dict[str, Any] = {
    "required_workflows": [PR_YML],
    "light_workflows": [PR_YML],
    "ignored_workflows": [f"{DIRECTORY}light-cancel-pr-ci.yml", f"{DIRECTORY}visual-update.yml"],
    "required_checks": {PR_YML: ["Lint and Markdown format", "Build and test"]},
}
"""The trusted lifecycle of DFXswiss/app after both."""
PRESENT = ("light-cancel-pr-ci.yml", "pr.yml", "visual-update.yml")
FILES = [
    {"filename": "src/a.py", "status": "modified"},
    {"filename": "b.md", "status": "renamed", "previous_filename": "c.md"},
]


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


@dataclass
class Noted(built.Answers):
    """The answers of a build with every read it asked."""

    asked: list[tuple[str, Any]] = field(default_factory=list)
    tips: list[str | GitHubAppError] = field(default_factory=list)
    """The tips of a base that moves, one read after the other; empty: it stands at `TIP`."""
    trees: dict[str, Any] = field(default_factory=dict)
    """The listing of the workflows at a commit; at any other one it is the answer of `listing_at`."""

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append((path, params))
        if path == tip_at() and self.tips:
            tip = self.tips.pop(0)
            if isinstance(tip, GitHubAppError):
                raise tip
            return {"object": {"sha": tip}}
        if path == listing_at() and params["ref"] in self.trees:
            tree = self.trees[params["ref"]]
            if isinstance(tree, GitHubAppError):
                raise tree
            return tree
        return await super().get(path, params)

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        self.asked.append((path, params))
        return await super().items(path, key=key, params=params, max_pages=max_pages)

    def of_base(self) -> list[tuple[str, Any]]:
        """The reads this rule may add: the tip of the base and the listing of its workflows."""
        return [ask for ask in self.asked if ask[0] in (tip_at(), listing_at())]


def tip_at(base: str = "develop") -> str:
    return f"/repos/{built.REPO}/git/ref/heads/{base}"


def listing_at() -> str:
    return f"/repos/{built.REPO}/contents/.github/workflows"


def entry(name: str) -> dict[str, Any]:
    """A file of `.github/workflows` as GitHub's listing names it."""
    return {"name": name, "path": f"{DIRECTORY}{name}"}


def workflow(path: Any, suite: int | None, conclusion: str | None = "skipped", number: int = NUMBER) -> dict[str, Any]:
    status = "in_progress" if conclusion is None else "completed"
    return {"id": 1000 + (suite or 0), "path": path, "status": status, "conclusion": conclusion, "run_attempt": 1,
            "created_at": "2026-12-31T10:00:00Z", "check_suite_id": suite,
            "pull_requests": [{"number": number}]}  # fmt: skip


def head(*paths: str, conclusion: str | None = "skipped", number: int = NUMBER) -> Noted:
    """A head whose light checks passed, with one run of each of `paths` whose only job has the same conclusion."""
    found, base = built.world(), f"/repos/{built.REPO}"
    read = Noted(found.answers, found.files, found.pulls)
    status = "in_progress" if conclusion is None else "completed"
    runs = [run_("Lint and Markdown format", ident=1), run_("Build and test", ident=2)]
    runs += [
        {**run_("cancel older run", "", 100 + at, status, 100 + at), "conclusion": conclusion}
        for at, _ in enumerate(paths)
    ]
    flows = [workflow(path, 100 + at, conclusion, number) for at, path in enumerate(paths)]
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = {"check_runs": runs}
    read.answers[f"{base}/actions/runs"] = {"workflow_runs": [workflow(PR_YML, 1, "success"), *flows]}
    read.answers[f"{base}/pulls/{NUMBER}/files"] = [dict(item) for item in FILES]
    read.answers.update({f"{base}/check-runs/{run['id']}/annotations": [] for run in runs})
    read.answers[tip_at()] = {"object": {"sha": TIP}}
    read.answers[listing_at()] = [entry(name) for name in PRESENT]
    return read


@pytest.fixture
def app(rules: Rules) -> Rules:
    rules.config = {**built.CONFIG, "lifecycle": LIFECYCLE}
    return rules


@pytest.mark.parametrize("paths", [CANCELLERS, (GONE,)], ids=["#2700", "#2716 and #2720"])
def test_a_finished_head_is_not_held_by_the_deleted_cancellers(app: Rules, paths: tuple[str, ...]) -> None:
    """The run lists of the three heads held on 2026-12-31: #2700 had a run of all six workflows, #2716 and #2720 one
    of the last alone, so the two are one case."""
    read = head(*paths)
    facts = built.build(read).facts
    assert (facts["checks"], facts["red_checks"], facts["light_missing"]) == ("success", False, False)
    assert facts["check_details"] == {"not_started": [], "helpers": ["cancel older run"], "time_limit": []}
    assert checks.RUNNING not in facts
    # one listing for all of them, at the commit the base points to, which the end of the build reads once more
    assert read.of_base() == [(tip_at(), None), (listing_at(), {"ref": TIP}), (tip_at(), None)]


def test_a_head_without_such_a_run_asks_nothing_more(app: Rules) -> None:
    for paths in ((), (LIFECYCLE["ignored_workflows"][0],)):
        read = head(*paths)
        assert built.build(read).facts["checks"] == "success"
        assert read.of_base() == []


def test_a_run_linked_only_to_a_stacked_pull_request_is_left_out_as_well(app: Rules) -> None:
    """Its check run stands at the same head, as one of an ignored workflow does (`_ignored_suites`)."""
    assert built.build(head(GONE, number=99)).facts["checks"] == "success"


def of_runs(read: Noted) -> bool:
    return any(path.endswith("/actions/runs") for path, _ in read.asked)


@pytest.mark.parametrize("config", [{}, {"lifecycle": {"required_workflows": []}}], ids=["no lifecycle", "empty"])
def test_a_repository_whose_lifecycle_names_no_workflow_is_not_held(app: Rules, config: dict[str, Any]) -> None:
    """The last ignored entry went with its workflow. Red before: the workflow runs were read only where the lifecycle
    names one."""
    app.config = {**{name: value for name, value in built.CONFIG.items() if name != "lifecycle"}, **config}
    read = head(GONE)
    assert built.build(read).facts["checks"] == "success"
    assert of_runs(read)
    read = head()  # no skipped check run: the workflow runs are not asked
    assert built.build(read).facts["checks"] == "success"
    assert not of_runs(read)
    read = head(GONE)
    fails(lambda: f"/repos/{built.REPO}/actions/runs", "unavailable", 502)(read)
    assert built.build(read).facts["checks"] == "failure"
    assert read.of_base() == []


def test_a_skipped_check_run_without_a_suite_belongs_to_no_deleted_workflow(app: Rules) -> None:
    """Nothing ties it to a workflow run, so it stays a check and the workflow runs are not asked for it."""
    app.config = {name: value for name, value in built.CONFIG.items() if name != "lifecycle"}
    read = head()
    runs = read.answers[f"/repos/{built.REPO}/commits/{HEAD}/check-runs"]["check_runs"]
    runs.append(run_("cancel older run", "skipped", None, ident=100))
    read.answers[f"/repos/{built.REPO}/check-runs/100/annotations"] = []
    assert built.build(read).facts["checks"] == "failure"
    assert not of_runs(read)
    assert read.of_base() == []


def test_a_head_with_nothing_but_such_runs_does_not_pass(app: Rules) -> None:
    app.config = {**built.CONFIG, "lifecycle": {"required_workflows": [], "ignored_workflows": [PR_YML]}}
    read, root = head(GONE), f"/repos/{built.REPO}/commits"
    read.answers[f"{root}/{HEAD}/check-runs"]["check_runs"] = [run_("cancel older run", "skipped", 100, ident=100)]
    read.answers[f"{root}/{built.MERGE}/check-runs"] = {"check_runs": []}
    assert built.build(read).facts["checks"] == "none"


# ------------------------------------------------------------------------------------------------ what stays a check


Change = Callable[[Noted], object]


def lists(*entries: Any) -> Change:
    return lambda read: read.answers.update({listing_at(): list(entries)})


def fails(path: Callable[[], str], code: str, status: int) -> Change:
    return lambda read: read.answers.update({path(): GitHubAppError(code, status)})


def touches(**item: Any) -> Change:
    """The pull request's own change names one file more."""

    def change(read: Noted) -> None:
        read.answers[f"/repos/{built.REPO}/pulls/{NUMBER}/files"].append(item)
        read.pulls = [pull(changed_files=len(FILES) + 1)]

    return change


NAMES = [entry(name) for name in PRESENT]
FILE = GONE.removeprefix(DIRECTORY)
STAYS: dict[str, tuple[Change, bool]] = {
    # what is different, and whether the base is asked at all
    "the base still has it": (lists(*NAMES, entry(FILE)), True),
    # a listing out of GitHub's form: the first three name the workflow the base still has
    "an entry named by its path": (lists(*NAMES, {"name": GONE, "path": GONE}), True),
    "an entry with another name than its path": (lists(*NAMES, {"name": "x.yml", "path": GONE}), True),
    "an entry with another path than its name": (lists(*NAMES, {"name": FILE, "path": "x.yml"}), True),
    "an entry without a path": (lists(*NAMES, {"name": "x.yml"}), True),
    "an entry of a directory below": (lists(*NAMES, entry(f"sub/{FILE}")), True),
    "an entry named twice": (lists(*NAMES, NAMES[0]), True),
    "the tree does not read": (fails(listing_at, "unavailable", 502), True),
    "the tree is not found": (fails(listing_at, "not_found", 404), True),
    "the tip does not read": (fails(tip_at, "unavailable", 502), True),
    "the tree is empty": (lists(), True),
    "the tree is no list": (lambda read: read.answers.update({listing_at(): {"name": "pr.yml"}}), True),
    "an entry without a name": (lists(*NAMES, {"path": "x"}), True),
    "an entry with an empty name": (lists(*NAMES, entry("")), True),
    "the tree may be cut": (lists(*[entry(f"{at}.yml") for at in range(hubfacts.LISTING_MAX)]), True),
    "the pull request adds it": (touches(filename=GONE, status="added"), False),
    "the pull request changes it": (touches(filename=GONE, status="modified"), False),
    "the pull request deletes it": (touches(filename=GONE, status="removed"), False),
    "the pull request renames it": (
        touches(filename=f"{DIRECTORY}new.yml", status="renamed", previous_filename=GONE),
        False,
    ),
    "a file is missing in the list": (lambda read: setattr(read, "pulls", [pull(changed_files=3)]), False),
    "the files do not read": (
        fails(lambda: f"/repos/{built.REPO}/pulls/{NUMBER}/files", "unavailable", 502),
        False,
    ),
    "an entry of the files out of form": (touches(filename="d.md", status="renamed"), False),
}


@pytest.mark.parametrize("name", STAYS)
def test_what_is_not_proven_keeps_the_run_a_check_of_the_head(app: Rules, name: str) -> None:
    change, asks = STAYS[name]
    read = head(GONE)
    change(read)
    facts = built.build(read).facts
    assert facts["checks"] == "failure"
    assert facts["check_details"]["helpers"] == []
    assert bool(read.of_base()) is asks
    assert read.of_base().count((tip_at(), None)) == asks  # nothing was left out, so the end of the build asks nothing


# ------------------------------------------------------------------------- a list GitHub names more entries of


@dataclass
class Paged:
    """The answers of a head behind the reader's App client, in GitHub's form: a list under a key with its
    `total_count`, which names `more` entries than the page holds at the path `at`."""

    read: Noted
    at: str = ""
    more: int = 0

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        try:
            data = await self.read.get(path, params)
        except KeyError:
            raise GitHubAppError("not_found", 404) from None
        for key in ("check_runs", "workflow_runs"):
            if isinstance(data, dict) and key in data:
                data = {**data, "total_count": len(data[key]) + (self.more if path == self.at else 0)}
        return RestAnswer(data)


@pytest.mark.parametrize(
    "at",
    [f"commits/{HEAD}/check-runs", f"commits/{built.MERGE}/check-runs", "actions/runs"],
    ids=["head", "merge commit", "workflow runs"],
)
@pytest.mark.parametrize("more", [0, 1])
def test_a_list_that_lacks_an_entry_leaves_nothing_out(app: Rules, at: str, more: int) -> None:
    """The entry GitHub counts and does not give may be a failed run of the suite. Red before: `checks` was `success`
    with every one of the lists cut."""
    paged = Paged(head(GONE), f"/repos/{built.REPO}/{at}", more)
    read = hubfacts.AppRead(cast(Any, paged), lambda: NOW)
    facts = asyncio.run(hubfacts.build(read, built.REPO, NUMBER, protected=(), now=NOW)).facts
    assert facts["checks"] == ("failure" if more else "success")
    assert bool(paged.read.of_base()) is not bool(more)


@pytest.mark.parametrize(
    ("pages", "whole"),
    [
        ([([1, 2], 2)], True),
        ([([], 0)], True),
        ([([1, 2], 1)], True),
        ([([1, 2], 3)], False),
        ([([1, 2], None)], False),
        ([([1, 2], True)], False),
        ([([1, 2], "2")], False),
        ([([1, None], 2)], False),
        ([([1, 2], 3), ([3], 3)], True),
        ([([1, 2], 3), ([3], 4)], False),
        # one ended or left between the two pages: the higher number counts
        ([([1, 2], 4), ([3], 3)], False),
        # a new one came between the two pages and moved the second to the next page
        ([([1, 2], 3), ([2, 3], 4)], False),
    ],
)
def test_a_list_is_whole_only_when_it_names_as_many_as_github_counts(
    pages: list[tuple[list[int | None], Any]], whole: bool
) -> None:
    async def rest(path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        idents, total = pages[params["page"] - 1]
        link = '<https://api.github.com/x>; rel="next"' if params["page"] < len(pages) else ""
        return RestAnswer({"check_runs": [{"id": ident} for ident in idents], "total_count": total}, link)

    read = hubfacts.AppRead(cast(Any, SimpleNamespace(rest=rest)), lambda: NOW)
    for _ in range(2):  # the second time from the build's own answers
        found = asyncio.run(read.items("/repos/o/r/commits/x/check-runs", key="check_runs"))
        assert found == [{"id": ident} for idents, _total in pages for ident in idents]
        assert isinstance(found, hubfacts.Cut) is not whole


# ------------------------------------------------------------------------------ a base that moves during the build


def test_a_workflow_restored_during_the_build_is_never_left_out(app: Rules) -> None:
    """Red before: the build kept `success` from the listing at its first tip. The next build judges the new base."""
    read = head(GONE)
    read.tips, read.trees = [TIP, MOVED], {MOVED: [*NAMES, entry(FILE)]}
    with pytest.raises(hubfacts.Moved):
        built.build(read)
    read.tips = [MOVED]
    assert built.build(read).facts["checks"] == "failure"


def test_a_base_that_moves_without_the_workflow_keeps_the_build(app: Rules) -> None:
    """One new judgement, whatever happens to the base after it: a base that moves often starves no build."""
    read = head(GONE)
    read.tips, read.trees = [TIP, MOVED, "9" * 40], {MOVED: [*NAMES, entry("new.yml")]}
    assert built.build(read).facts["checks"] == "success"
    judged = [(tip_at(), None), (listing_at(), {"ref": TIP}), (tip_at(), None), (listing_at(), {"ref": MOVED})]
    assert read.of_base() == judged


UNREADABLE = GitHubAppError("unavailable", 502)


@pytest.mark.parametrize(
    ("last", "tree"),
    [(UNREADABLE, NAMES), (MOVED, UNREADABLE), (MOVED, []), (MOVED, [{"name": GONE, "path": GONE}])],
    ids=["the tip", "the listing", "an empty listing", "a listing out of form"],
)
def test_a_moved_base_that_does_not_read_holds_the_head(app: Rules, last: str | GitHubAppError, tree: Any) -> None:
    read = head(GONE)
    read.tips, read.trees = [TIP, last], {MOVED: tree}
    with pytest.raises(hubfacts.Moved):
        built.build(read)
    assert not read.tips


@pytest.mark.parametrize("restored", [False, True])
def test_where_the_platform_runs_the_checks_one_read_of_the_tip_serves_both(
    monkeypatch: pytest.MonkeyPatch, restored: bool
) -> None:
    monkeypatch.setattr("agent_hub.coordinator.light.platform_runs", lambda _repo: True)
    read = head(GONE)
    read.tips, read.trees = [MOVED], {MOVED: [*NAMES, *([entry(FILE)] if restored else [])]}

    async def end() -> None:
        definition = await hubfacts._definition(read, built.REPO, TIP)
        assert definition is not None
        found = await hubfacts._still(
            read, built.REPO, NUMBER, pull(), head=HEAD, base_ref="develop", noticing=(), tip=TIP,
            definition=definition, excluded=hubfacts.Excluded(TIP, frozenset({GONE})),
        )  # fmt: skip
        assert found == {hubfacts.BASE_TIP: MOVED}

    if restored:
        with pytest.raises(hubfacts.Moved):
            asyncio.run(end())
    else:
        asyncio.run(end())
    assert read.of_base() == [(tip_at(), None), (listing_at(), {"ref": MOVED})]


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("failure", "failure"),
        ("cancelled", "failure"),
        ("timed_out", "failure"),
        ("neutral", "failure"),
        ("action_required", "failure"),
        (None, "pending"),
    ],
)
def test_any_other_run_of_a_deleted_workflow_counts(app: Rules, conclusion: str | None, expected: str) -> None:
    read = head(GONE, conclusion=conclusion)
    facts = built.build(read).facts
    assert facts["checks"] == expected
    assert (checks.RUNNING in facts) is (conclusion is None)
    assert read.of_base() == []


@pytest.mark.parametrize(
    "named",
    [
        {"required_workflows": [PR_YML, GONE]},
        {"conditional_workflows": [{"workflow": GONE, "base_branches": ["develop"], "labels_any": []}]},
        # the condition does not hold for this pull request
        {"conditional_workflows": [{"workflow": GONE, "base_branches": ["main"], "labels_any": ["other"]}]},
        {"light_workflows": [PR_YML, GONE]},
        {"required_checks": {**LIFECYCLE["required_checks"], GONE: ["cancel older run"]}},
    ],
    ids=["required", "conditional", "conditional elsewhere", "light", "with required checks"],
)
def test_a_workflow_the_trusted_configuration_names_always_counts(app: Rules, named: dict[str, Any]) -> None:
    app.config = {**built.CONFIG, "lifecycle": {**LIFECYCLE, **named}}
    read = head(GONE)
    assert built.build(read).facts["checks"] == "failure"
    assert read.of_base() == []


def as_release(read: Noted) -> None:
    """The pull request is the governed release, the only one that keeps `ignored_checks`."""
    read.answers[f"/repos/{built.REPO}/rules/branches/main"] = []
    read.answers[tip_at("main")] = {"object": {"sha": TIP}}
    source = {"sha": HEAD, "ref": "staging", "repo": {"full_name": "DFXswiss/agent"}}
    read.pulls = [pull(head=source, base={"ref": "main", "repo": {"default_branch": "develop"}})]


@pytest.mark.parametrize("release", [False, True], ids=["feature", "release"])
@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("completed", "failure"), ("completed", "cancelled"), ("in_progress", None), ("completed", None)],
    ids=["failed", "cancelled", "running", "no conclusion"],
)
def test_another_check_run_in_the_suite_of_a_skipped_run_is_never_hidden(
    app: Rules, monkeypatch: pytest.MonkeyPatch, status: str, conclusion: str | None, release: bool
) -> None:
    """GitHub adds a check run a workflow creates with its token to any suite of GitHub Actions on the commit
    (ADR-2111). Red before: the whole suite was left out, and `checks` was `success`."""
    if release:
        monkeypatch.setattr(built, "REPO", "dfxswiss/agent")
    read, root = head(GONE), f"/repos/{built.REPO}"
    other = {**run_("reported", "", 100, status, 300), "conclusion": conclusion}
    read.answers[f"{root}/commits/{HEAD}/check-runs"]["check_runs"].append(other)
    read.answers[f"{root}/check-runs/300/annotations"] = []
    if release:
        as_release(read)
    facts = built.build(read).facts
    assert facts["checks"] == "failure"
    assert (checks.RUNNING in facts) is (status == "in_progress")
    assert checks.IGNORED not in facts
    assert facts["check_details"]["helpers"] == []


def test_a_budget_that_holds_the_reader_holds_the_build(app: Rules) -> None:
    read = head(GONE)
    fails(listing_at, "rate_limited", 403)(read)
    with pytest.raises(GitHubAppError, match="rate_limited"):
        built.build(read)


def left_out(read: Noted, *flows: dict[str, Any], **change: Any) -> frozenset[int] | None:
    """`_left_out` of these workflow runs as the build reads them, each suite with one skipped check run."""
    read.answers[f"/repos/{built.REPO}/actions/runs"] = {"workflow_runs": list(flows)}

    async def run() -> frozenset[int] | None:
        runs, others = await hubfacts._commit_runs(read, built.REPO, HEAD, NUMBER)
        named: dict[str, Any] = {
            "config": {"lifecycle": LIFECYCLE},
            "ignored_names": set(LIFECYCLE["ignored_workflows"]),
            "files": FILES,
            "runs": runs,
            "others": others,
            "check_runs": hubfacts._runs_in(run_("job", "skipped", one["check_suite_id"]) for one in flows),
            "whole": True,
        }
        tip = change.pop("tip", None)
        suites, excluded = await hubfacts._left_out(read, built.REPO, "develop", tip, **{**named, **change})
        ignored = hubfacts._ignored_suites({**named, **change}["ignored_names"], runs, others)
        assert (excluded is None) is (suites is None or suites == ignored)  # named only for a deleted workflow
        return suites

    return asyncio.run(run())


@pytest.mark.parametrize(
    "run",
    [
        workflow(GONE, None),
        workflow(None, 9),
        workflow("dynamic/github-code-scanning/codeql", 9),
        workflow(f"{DIRECTORY}sub/gone.yml", 9),
    ],
    ids=["no check suite", "no path", "a workflow of GitHub", "no workflow file"],
)
def test_a_run_that_names_no_workflow_file_or_suite_counts(run: dict[str, Any]) -> None:
    read = head()
    ignored = workflow(LIFECYCLE["ignored_workflows"][0], 5)
    assert left_out(read, ignored, run) == frozenset({5})
    assert read.of_base() == []


def test_the_ignored_workflows_stay_left_out_beside_a_deleted_one() -> None:
    read = head()
    flows = [workflow(LIFECYCLE["ignored_workflows"][0], 5, "failure"), workflow(GONE, 6), workflow(PR_YML, 7)]
    assert left_out(read, *flows, tip=TIP) == frozenset({5, 6})
    assert read.of_base() == [(listing_at(), {"ref": TIP})]  # the build knew the tip already


@pytest.mark.parametrize(
    ("other", "left"),
    [
        (workflow(CANCELLERS[0], 6), True),
        (workflow(CANCELLERS[0], 6, number=99), True),
        (workflow(CANCELLERS[0], 6, "failure"), False),
        (workflow(CANCELLERS[0], 6, None), False),
        (workflow(f"{DIRECTORY}{PRESENT[0]}", 6), False),
        (workflow(f"{DIRECTORY}heavy.yml", 6), False),
        (workflow(None, 6), False),
        (workflow(GONE, 6, "failure", number=99), False),
    ],
    ids=["deleted too", "deleted too, stacked", "failed", "running", "ignored", "on the base", "no path", "stacked"],
)
def test_every_workflow_run_of_the_suite_meets_the_conditions(other: dict[str, Any], left: bool) -> None:
    read = head()
    read.answers[listing_at()].append(entry("heavy.yml"))
    found = left_out(read, workflow(GONE, 6), other, ignored_names=set())
    assert found == (frozenset({6}) if left else frozenset())


def test_a_suite_without_a_listed_check_run_counts() -> None:
    read = head()
    assert left_out(read, workflow(GONE, 6), check_runs=[]) == frozenset()
    assert read.of_base() == []


def test_workflow_runs_that_did_not_read_leave_nothing_out() -> None:
    read = head()
    assert left_out(read, runs=None) is None
    assert left_out(read, runs=None, ignored_names=set()) == frozenset()
    assert read.of_base() == []


def test_a_configuration_without_a_lifecycle_names_no_workflow() -> None:
    assert hubfacts._configured({}) == set()


# ------------------------------------------------------------------------------------------ every fact of the checks


def test_the_checks_beside_open_rows_and_the_triage_leave_out_the_same_runs(app: Rules) -> None:
    read = head(GONE)
    rows = {"context": checks.HEAVY_ROWS, "state": "pending"}
    path = f"/repos/{built.REPO}/commits/{HEAD}/status"
    read.answers[path] = {"statuses": [*read.answers[path]["statuses"], rows], "total_count": 2}
    facts = asyncio.run(hubfacts.build(read, built.REPO, NUMBER, protected=(), now=NOW, triage=True)).facts
    assert facts["checks"] == "pending"  # the rows alone
    assert facts[checks.LIGHT_ALONE] == {"red": False, "checks": "success"}
    assert (facts["triage"]["red"], facts["triage"]["checks"]) == (False, "success")


def test_the_release_page_names_the_left_out_runs(app: Rules, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(built, "REPO", "dfxswiss/agent")
    read = head(GONE)
    as_release(read)
    facts = built.build(read).facts
    assert facts[checks.IGNORED] == {"runs": [100], "suites": [100], "red_checks": False}


# ------------------------------------------------------------------------------------------------ what a build costs


def test_all_pull_requests_of_a_base_share_one_listing_per_commit() -> None:
    github, cache = GitHub(requests.world()), KeptAnswers()
    path = f"{requests.ROOT}/.github/workflows"
    github.world.answers[path] = NAMES
    expected = frozenset(f"{DIRECTORY}{name}" for name in PRESENT)
    for tip in (TIP, TIP, MOVED):
        read = requests.reader(github, cache)
        assert asyncio.run(hubfacts._base_workflows(read, requests.STORED, tip)) == expected
    assert github.asked == 2  # one for each of the two commits
    assert asyncio.run(hubfacts._base_workflows(requests.reader(github, cache), requests.STORED, None)) is None
    assert github.asked == 2


def test_the_listing_stands_on_the_base_only_at_its_proven_tip() -> None:
    """A build that read it at another commit than the proven tip is not remembered (`_covers`), in any repository."""
    repo = "DFXswiss/app"
    held = replace(mirrored_with(mirror_status(77)), repo=repo)
    path = f"/repos/{repo}/contents/.github/workflows"
    ask = hubfacts.Ask("one", path, (("ref", TIP),))
    read = cast(hubfacts.AppRead, None)
    found = []
    for proven in (TIP, MOVED, None):
        tips = {} if proven is None else {"develop": proven}
        job = cast(hubfacts._Job, SimpleNamespace(held=held, tips=tips))
        found.append(hubfacts._covers(read, ask, job, "develop", None))
    assert found == [{"develop": TIP}, None, None]
    assert not hubfacts._defined(held, path, (("ref", "develop"),))


# ------------------------------------------------------------------------ a base that deletes a workflow, no push


SKIPPED = mirror.run(30, "completed", 4, conclusion="skipped", name="cancel older run", suite=730)
OLDER = State(
    runs=[*GREEN, SKIPPED],
    flows=[DONE, flow(1, "completed", 4, conclusion="skipped", suite=730, run_id=930, path=GONE)],
)
"""A finished head of a branch that still has the canceller."""
CLEAN = {
    "review1_on_head": True,
    "review1_result": "no_defect",
    "review2_on_head": True,
    "review2_result": "no_defect",
}


def base_has(lane: Lane, tip: str, *names: str) -> None:
    answers = lane.github.world.answers
    answers[f"/repos/{requests.REPO}/git/ref/heads/develop"] = {"object": {"sha": tip}}
    answers[f"{requests.ROOT}/.github/workflows"] = [entry(name) for name in names]


def held_lane(stored: Desk, monkeypatch: pytest.MonkeyPatch, *, current: bool) -> Lane:
    """The head held by the canceller its base still has, its facts kept and nothing due. `current`: whether the
    reader's merge state is current when the base is pushed."""
    scene = Scene(stored, monkeypatch, OLDER)
    # the rows of the scene were written at the database's time, and a push moves `changed_at` only forward
    scene.clock.advance((datetime.now(UTC) - scene.clock()).total_seconds())
    lane = Lane(scene, monkeypatch)
    scene.reader(**CLEAN, mergeable="clean", mergeable_head_sha=requests.HEAD, mergeable_current=current)
    base_has(lane, requests.BASE, "ci.yml", GONE.removeprefix(DIRECTORY))
    lane.ready()
    assert lane.kept()[0]["checks"] == "failure"
    lane.due()
    assert lane.build() == 0  # the listing at the proven tip lets the build be remembered
    assert due(lane) == []
    return lane


def due(lane: Lane) -> list[int]:
    with lane.stored.desk.hub.pool.connection() as connection:
        return [found.number for found in hubfacts.due(connection, lane.scene.clock())]


def deleted(lane: Lane) -> list[handoff.Read]:
    """The base deletes the canceller: GitHub's answers after it and its delivery of the push, handed off as the
    webhook's request does."""
    base_has(lane, NEXT, "ci.yml")
    now = lane.scene.clock.advance(5)
    push = {"ref": "refs/heads/develop", "before": requests.BASE, "after": NEXT, "forced": False, **OWNER}
    with storing(lane.stored.desk.hub.pool) as connection:
        return handoff.hand_off_safely(connection, "push", push, 900, now)


def test_the_push_that_deletes_the_workflow_makes_the_held_pull_request_due_at_once(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No push of the held branch, no wait: its next build finds the head finished."""
    lane = held_lane(stored, monkeypatch, current=True)
    assert handoff.Read(Key.pull(stored.repo, requests.NUMBER), "base_moved") in deleted(lane)
    assert due(lane) == [requests.NUMBER]
    assert lane.build() > 0
    assert lane.kept()[0]["checks"] == "success"


def test_without_a_change_of_its_row_the_held_pull_request_is_built_when_its_facts_aged(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push changes no column of a row whose merge state was not current: `REBUILD_S`, five minutes after its last
    build, is the longest wait of a finished pull request, and the build of before is not renewed."""
    lane = held_lane(stored, monkeypatch, current=False)
    deleted(lane)
    assert due(lane) == []
    lane.scene.clock.advance(hubfacts.REBUILD_S + 1)
    assert due(lane) == [requests.NUMBER]
    lane.stored.reconciled(lane.scene.clock())
    lane.scene.healthy()
    assert lane.build() > 0
    assert lane.kept()[0]["checks"] == "success"
