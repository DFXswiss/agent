"""Skipped runs of workflows the base deleted (ADR-695, addendum of 2026-12-31; `hubfacts._left_out`).

DFXswiss/app deleted six canceller workflows and their entries in `lifecycle.ignored_workflows` on 2026-12-31. Branches
from before still start them, and the only job of each is always skipped, so three finished heads stayed held with the
reason `checks`. Red on the old state: `test_a_finished_head_is_not_held_by_the_deleted_cancellers`.

`head` is GitHub as the build reads it (`test_hubfacts_build.Answers`) with every read noted; the last part runs the
real passes of builds (`test_hubfacts_unchanged.Lane`) over a push that deletes the workflow."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.automerge import hubfacts, unchanged
from agent_hub.automerge.rules import checks, guard_config
from agent_hub.pulls import handoff
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.queue import Key
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge import test_hubfacts_build as built
from tests.platform.hub.automerge import test_hubfacts_requests as requests
from tests.platform.hub.automerge import test_hubfacts_told as told
from tests.platform.hub.automerge.test_hubfacts_backend import mirror_status, mirrored_with
from tests.platform.hub.automerge.test_hubfacts_build import HEAD, NOW, NUMBER, Rules, pull, rules, run_
from tests.platform.hub.automerge.test_hubfacts_memo import FakeApp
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
FILES: list[dict[str, Any]] = [
    {"filename": "src/a.py", "status": "modified", "additions": 3, "deletions": 1},
    {"filename": "b.md", "status": "renamed", "previous_filename": "c.md"},
]


def pulled(**change: Any) -> dict[str, Any]:
    """GitHub's answer of the pull request, with its figures of `FILES`."""
    return pull(**{"changed_files": 2, "additions": 3, "deletions": 1, **change})


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


@dataclass
class Noted(built.Answers):
    """The answers of a build with every read it asked."""

    asked: list[tuple[str, Any]] = field(default_factory=list)
    tips: dict[str, list[str | GitHubAppError]] = field(default_factory=dict)
    """The tips of a branch that moves, one read after the other; none left: it stands where `answers` says."""
    trees: dict[str, Any] = field(default_factory=dict)
    """The listing of the workflows at a commit; at any other one it is the answer of `listing_at`."""

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append((path, params))
        for branch, tips in self.tips.items():
            if path == tip_at(branch) and tips:
                tip = tips.pop(0)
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
        """The reads this rule may add: the tips of the base and of the default branch, the listing of the workflows and
        the comparison with the head (the configuration is read through the stand-in of its rule, `configured`)."""
        forms = ("/git/ref/heads/", "/contents/.github/workflows", "/compare/")
        return [ask for ask in self.asked if any(form in ask[0] for form in forms)]


def tip_at(base: str = "develop") -> str:
    return f"/repos/{built.REPO}/git/ref/heads/{base}"


def compare_at(tip: str = TIP) -> str:
    return f"/repos/{built.REPO}/compare/{tip}...{HEAD}"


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


def jobs_at(run: int, attempt: int = 1) -> str:
    return f"/repos/{built.REPO}/actions/runs/{run}/attempts/{attempt}/jobs"


def job(ident: int, run: int, conclusion: str | None = "skipped", **change: Any) -> dict[str, Any]:
    """A job as GitHub lists it: its address names the workflow run and the job, whose ID is that of its check run (job
    159388083975 of run 51570587480 of DFXswiss/agent, read on 2026-12-31)."""
    address = f"https://github.com/{built.REPO}/actions/runs/{run}/job/{ident}"
    return {"id": ident, "run_id": run, "run_attempt": 1, "name": "cancel older run", "html_url": address,
            "status": "in_progress" if conclusion is None else "completed", "conclusion": conclusion,
            **change}  # fmt: skip


def written(ident: int, run: int, **change: Any) -> dict[str, Any]:
    """A check run a workflow wrote with its token, as GitHub lists it among the jobs of the run whose suite it was
    added to (159388167555 of run 51566923268 of DFXswiss/agent, written by the run 51570587480; ADR-2111)."""
    return {**job(ident, run), "html_url": f"https://github.com/{built.REPO}/runs/{ident}", "steps": [], **change}


def jobs_of(*jobs: dict[str, Any]) -> dict[str, Any]:
    """GitHub's whole list of the jobs of an attempt."""
    return {"total_count": len(jobs), "jobs": list(jobs)}


def head(*paths: str, conclusion: str | None = "skipped", number: int = NUMBER) -> Noted:
    """A head whose light checks passed, with one run of each of `paths` whose only job has the same conclusion."""
    found, base = built.world(), f"/repos/{built.REPO}"
    read = Noted(found.answers, found.files, [pulled()])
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
    for at, _ in enumerate(paths):
        read.answers[jobs_at(1100 + at)] = {"total_count": 1, "jobs": [job(100 + at, 1100 + at, conclusion)]}
    read.answers[tip_at()] = {"object": {"sha": TIP}}
    read.answers[listing_at()] = [entry(name) for name in PRESENT]
    for tip in (TIP, MOVED):
        read.answers[compare_at(tip)] = {"files": [dict(item) for item in FILES]}
    return read


@pytest.fixture
def app(rules: Rules) -> Rules:
    rules.config = {**built.CONFIG, "lifecycle": LIFECYCLE}
    return rules


def lifecycle(**change: Any) -> dict[str, Any]:
    """The trusted configuration with another lifecycle."""
    return {**built.CONFIG, "lifecycle": {**LIFECYCLE, **change}}


CONDITIONAL = {"conditional_workflows": [{"workflow": GONE, "base_branches": ["develop"], "labels_any": []}]}


def configured(monkeypatch: pytest.MonkeyPatch, app: Rules, at: dict[str, Any]) -> list[str]:
    """The trusted configuration by the ref that asks for it: `at` names a commit's, any other ref has the one of `app`.
    The answer lists the refs asked."""
    asked: list[str] = []

    async def trusted(read: Any, repo: str, ref: str) -> Any:
        asked.append(ref)
        found = at.get(ref, app.config)
        if isinstance(found, Exception):
            raise found
        return found

    modules = {**app.modules(), "guard_config": SimpleNamespace(trusted=trusted)}
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    return asked


@pytest.mark.parametrize("paths", [CANCELLERS, (GONE,)], ids=["#2700", "#2716 and #2720"])
def test_a_finished_head_is_not_held_by_the_deleted_cancellers(app: Rules, paths: tuple[str, ...]) -> None:
    """The run lists of the three heads held on 2026-12-31: #2700 had a run of all six workflows, #2716 and #2720 one
    of the last alone, so the two are one case."""
    read = head(*paths)
    facts = built.build(read).facts
    assert (facts["checks"], facts["red_checks"], facts["light_missing"]) == ("success", False, False)
    assert facts["check_details"] == {"not_started": [], "helpers": ["cancel older run"], "time_limit": []}
    assert checks.RUNNING not in facts
    # one listing and one comparison for all of them, at the commit the base points to, read again at the end
    judged = [(tip_at(), None), (listing_at(), {"ref": TIP}), (compare_at(), None)]
    assert read.of_base() == [*judged, (tip_at(), None)]
    # and the jobs of each run once, which prove its check run, though the lists of the head and of the merge commit
    # both name the run here
    assert of_jobs(read) == [(jobs_at(1100 + at), {"per_page": 100}) for at, _ in enumerate(paths)]


def of_jobs(read: Noted) -> list[tuple[str, Any]]:
    """The reads of the jobs of workflow runs."""
    return [ask for ask in read.asked if ask[0].endswith("/jobs")]


def test_a_head_without_such_a_run_asks_nothing_more(app: Rules) -> None:
    for paths in ((), (LIFECYCLE["ignored_workflows"][0],)):
        read = head(*paths)
        assert built.build(read).facts["checks"] == "success"
        assert read.of_base() == []
        assert of_jobs(read) == []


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
    facts = built.build(read).facts
    assert (facts["checks"], facts[checks.WORKFLOW_RED], facts[checks.WITHHELD]) == ("failure", True, True)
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
    """The comparison of the base's tip with the head names another file than GitHub's list of the pull request, which
    may be of another merge base with the same figures: the comparison decides."""
    return compares({"files": [FILES[0], item]})


def compares(answer: Any) -> Change:
    return lambda read: read.answers.update({compare_at(): answer})


NAMES = [entry(name) for name in PRESENT]
FILE = GONE.removeprefix(DIRECTORY)
STAYS: dict[str, Change] = {
    "the base still has it": lists(*NAMES, entry(FILE)),
    # a listing out of GitHub's form: the first three name the workflow the base still has
    "an entry named by its path": lists(*NAMES, {"name": GONE, "path": GONE}),
    "an entry with another name than its path": lists(*NAMES, {"name": "x.yml", "path": GONE}),
    "an entry with another path than its name": lists(*NAMES, {"name": FILE, "path": "x.yml"}),
    "an entry without a path": lists(*NAMES, {"name": "x.yml"}),
    "an entry of a directory below": lists(*NAMES, entry(f"sub/{FILE}")),
    "an entry named twice": lists(*NAMES, NAMES[0]),
    "the tree does not read": fails(listing_at, "unavailable", 502),
    "the tree is not found": fails(listing_at, "not_found", 404),
    "the tip does not read": fails(tip_at, "unavailable", 502),
    "the tree is empty": lists(),
    "the tree is no list": lambda read: read.answers.update({listing_at(): {"name": "pr.yml"}}),
    "an entry without a name": lists(*NAMES, {"path": "x"}),
    "an entry with an empty name": lists(*NAMES, entry("")),
    "the tree may be cut": lists(*[entry(f"{at}.yml") for at in range(hubfacts.LISTING_MAX)]),
    "the pull request adds it": touches(filename=GONE, status="added"),
    "the pull request changes it": touches(filename=GONE, status="modified"),
    "the pull request deletes it": touches(filename=GONE, status="removed"),
    "the pull request renames it": touches(filename=f"{DIRECTORY}x.yml", status="renamed", previous_filename=GONE),
    # the same file under a second way to write its path: red before, as paths are compared as they are written
    "the pull request adds it in another form": touches(filename=f"./{GONE}", status="added"),
    "the pull request renames it in another form": touches(
        filename=f"{DIRECTORY}x.yml", status="renamed", previous_filename=f"./{GONE}"
    ),
    "an entry of the files out of form": touches(filename="d.md", status="renamed"),
    "a file named twice": touches(filename="src/a.py", status="modified"),
    # in form, but not the files GitHub counts for the pull request
    "the comparison lacks a file": compares({"files": [FILES[0]]}),
    "the comparison names a file more": compares({"files": [*FILES, {"filename": "d.md", "status": "added"}]}),
    "the comparison adds other lines": compares({"files": [{**FILES[0], "additions": 4}, FILES[1]]}),
    "the comparison deletes other lines": compares({"files": [{**FILES[0], "deletions": 0}, FILES[1]]}),
    "the comparison does not read": fails(compare_at, "unavailable", 502),
    "the comparison is not found": fails(compare_at, "not_found", 404),
    "the comparison names no files": compares({"status": "ahead"}),
    "the comparison is no object": compares([]),
    "the comparison may be cut": compares(
        {"files": [{"filename": f"{at}.md", "status": "added"} for at in range(hubfacts.COMPARE_FILES)]}
    ),
}


PASSES = {
    "the tree does not read",
    "the tip does not read",
    "the comparison does not read",
    "the pull request adds it in another form",
    "the pull request renames it in another form",
    "an entry of the files out of form",
    "a file named twice",
    "the comparison lacks a file",
    "the comparison names a file more",
    "the comparison adds other lines",
    "the comparison deletes other lines",
    "the comparison is not found",
    "the comparison names no files",
    "the comparison is no object",
}
"""Those of `STAYS` a later read can still decide: one that failed, and a comparison that proves nothing."""


def known(facts: dict[str, Any], *, red: bool) -> None:
    """The skipped run holds the head; it is told as red (`red`) or withheld (`checks.WITHHELD`)."""
    assert (facts["checks"], facts["red_checks"], facts[checks.WORKFLOW_RED]) == ("failure", False, True)
    assert (checks.WITHHELD in facts, checks.UNREAD in facts) == (not red, False)


@pytest.mark.parametrize("name", STAYS)
def test_what_is_not_proven_keeps_the_run_a_check_of_the_head(app: Rules, name: str) -> None:
    """Red before (#5589): a skipped run of a deleted workflow was a red check while its exclusion did not read."""
    read = head(GONE)
    STAYS[name](read)
    facts = built.build(read).facts
    known(facts, red=name not in PASSES)
    assert facts["check_details"]["helpers"] == []
    assert read.of_base().count((tip_at(), None)) == 1  # nothing was left out, so the end of the build asks nothing


@pytest.mark.parametrize(
    ("said", "left", "unsure"),
    [
        ([], {1, 2}, set()),
        ([frozenset({"c"})], {1, 2}, set()),
        ([frozenset({"a"})], {2}, set()),
        ([hubfacts.OPEN], set(), {1, 2}),
        ([hubfacts.NEVER], set(), set()),
        # what is decided stays decided beside a read that is missing, in whatever order they come
        ([hubfacts.OPEN, frozenset({"a"})], set(), {2}),
        ([frozenset({"b"}), hubfacts.OPEN], set(), {1}),
        ([hubfacts.OPEN, hubfacts.NEVER], set(), set()),
        ([hubfacts.NEVER, hubfacts.OPEN], set(), set()),
    ],
)
def test_one_place_decides_what_an_answer_makes_of_a_skipped_run(
    said: list[hubfacts.Said], left: set[int], unsure: set[int]
) -> None:
    gone = {1: frozenset({"a"}), 2: frozenset({"b", "d"})}
    assert hubfacts._place(gone, said) == (frozenset(left), frozenset(unsure))


@pytest.mark.parametrize("name", ["it has the workflow", "its configuration names it", "its configuration is refused"])
def test_a_definite_answer_of_the_default_branch_decides_beside_an_unread_listing_of_the_base(
    app: Rules, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Red before (#5589): the first read that failed ended the questions, so the run was told as unread."""
    read = beside_main()
    read.trees[TIP] = UNREADABLE
    read.trees[OTHER] = [*NAMES, entry(FILE)] if name == "it has the workflow" else NAMES
    at = {"its configuration names it": lifecycle(**CONDITIONAL), "its configuration is refused": ValueError("x")}
    configured(monkeypatch, app, {OTHER: at[name]} if name in at else {})
    known(built.build(read).facts, red=True)
    read.trees[OTHER] = NAMES
    configured(monkeypatch, app, {})
    known(built.build(read).facts, red=False)  # the listing of the base can still read
    del read.trees[TIP]
    assert built.build(read).facts["checks"] == "success"


@pytest.mark.parametrize("name", ["comparison", "jobs"])
@pytest.mark.parametrize("kind", ["404", "it proves nothing"])
def test_an_answer_that_goes_on_proving_nothing_stays_unread_until_a_proof(app: Rules, name: str, kind: str) -> None:
    """However long it does: every build asks again, so a proof still releases the head, and the notice alone ends the
    doubt (`store.WITHHELD_S`)."""
    read, kept = head(GONE), KeptAnswers()
    path = compare_at() if name == "comparison" else jobs_at(1100)
    whole = read.answers[path]
    short = {"files": [FILES[0]]} if name == "comparison" else {**whole, "total_count": 2}
    lasting = GitHubAppError("not_found", 404) if kind == "404" else short
    for hours, answer in enumerate((GitHubAppError("unavailable", 502), lasting, lasting)):
        read.answers[path] = answer
        facts, faults = one_pass(read, kept, NOW + timedelta(hours=hours))
        known(facts, red=False)
        assert hubfacts.UNFIT in faults
    read.answers[path] = whole
    assert one_pass(read, kept, NOW + timedelta(hours=3))[0]["checks"] == "success"


@pytest.mark.parametrize("beside", ["reads", "is refused too", "proves nothing"])
def test_a_listing_github_refuses_orders_no_early_build(app: Rules, beside: str) -> None:
    """A refusal passes by no later read, so each build of the head waits for its usual time (`hubfacts.PASSING`, the
    builds again at the waits of `told.AGAIN_S`). Red before (Review 2 of #5589): it was noted as `UNFIT`. What is asked
    beside it is noted neither: `develop` asks nothing more then."""
    read, kept = head(GONE), KeptAnswers()
    fails(listing_at, "forbidden", 403)(read)
    if beside == "is refused too":
        fails(compare_at, "forbidden", 403)(read)
    elif beside == "proves nothing":
        read.answers[compare_at()] = {"files": [FILES[0]]}
    for minutes in (0, 5, 10):
        facts, faults = one_pass(read, kept, NOW + timedelta(minutes=minutes))
        known(facts, red=False)
        assert faults == ["forbidden"]
        assert hubfacts.PASSING.isdisjoint(faults)
    fails(listing_at, "unavailable", 502)(read)  # one that passes by itself is asked again soon, as ever
    assert not hubfacts.PASSING.isdisjoint(one_pass(read, kept, NOW + timedelta(minutes=15))[1])


@pytest.mark.parametrize("more", [0, 1])
def test_a_first_404_of_the_listing_hides_no_workflow_the_pull_request_adds(app: Rules, more: int) -> None:
    """The first workflow of a repository, over the reader that waits for a second `404`. Red before (#5589): the
    `404` ended the questions before the comparison was asked, and the run was told as unread."""
    read, kept = head(GONE), KeptAnswers()
    fails(listing_at, "not_found", 404)(read)
    read.answers[f"/repos/{built.REPO}/commits/{TIP}"] = {"sha": TIP}
    read.pulls = [pulled(changed_files=2 + more, additions=3 + 4 * more)]
    read.answers[compare_at()] = {"files": [*FILES, ADDED][: 2 + more]}
    for after, red in ((0, bool(more)), (hubfacts.DEFINITION_SETTLES_S, True)):
        facts, faults = one_pass(read, kept, NOW + timedelta(seconds=after))
        known(facts, red=red)
        assert (hubfacts.UNPROVEN in faults) is (after == 0)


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
    assert (facts[checks.WORKFLOW_RED], checks.WITHHELD in facts) == (bool(more), bool(more))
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
        # no number of entries: red before for the negative ones, which no list falls short of
        ([([1, 2], -1)], False),
        ([([], -1)], False),
        ([([], False)], False),
        ([([1, 2], 3), ([3], -1)], False),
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


@pytest.mark.parametrize("changed", [2, 0, -1, True, False, None, "2", 2.0])
def test_a_number_of_changed_files_out_of_form_proves_no_list(changed: Any) -> None:
    """Red before for -1, True and False, which every list of files satisfies."""
    found = asyncio.run(hubfacts.changed_files(head(), built.REPO, NUMBER, changed))
    assert found == (FILES if type(changed) is int and changed >= 0 else None)


# ------------------------------------------------------------------------------ a base that moves during the build


def brings_it_back(read: Noted, _at: dict[str, Any]) -> None:
    read.trees[MOVED] = [*NAMES, entry(FILE)]


def configures_it(_read: Noted, at: dict[str, Any]) -> None:
    """A push of the configuration alone; the answer by the branch's name is still the one from before it."""
    at[MOVED] = lifecycle(**CONDITIONAL)


def moves_the_merge_base(read: Noted, _at: dict[str, Any]) -> None:
    """The same figures and the same list of the pull request, and against the new base the head adds the workflow."""
    read.answers[compare_at(MOVED)] = {"files": [FILES[0], {"filename": GONE, "status": "added"}]}


def pushes_something_else(read: Noted, _at: dict[str, Any]) -> None:
    read.trees[MOVED] = [*NAMES, entry("new.yml")]


@pytest.mark.parametrize(
    ("push", "expected"),
    [
        (brings_it_back, "failure"),
        (configures_it, "failure"),
        (moves_the_merge_base, "failure"),
        (pushes_something_else, "success"),
    ],
)
def test_a_push_to_the_base_during_the_build_leaves_the_decision_to_the_next_build(
    app: Rules, monkeypatch: pytest.MonkeyPatch, push: Callable[[Noted, dict[str, Any]], None], expected: str
) -> None:
    """Red before for the second and the third: the build judged the moved base by its listing alone and kept
    `success`. Now no build that left a run out stands on another tip than its own, and the next one judges the new
    base as a whole."""
    read, at = head(GONE), dict[str, Any]()
    push(read, at)
    refs = configured(monkeypatch, app, at)
    read.tips["develop"] = [TIP, MOVED]
    with pytest.raises(hubfacts.Moved):
        built.build(read)
    assert read.tips["develop"] == []
    judged = [(tip_at(), None), (listing_at(), {"ref": TIP}), (compare_at(), None)]
    assert read.of_base() == [*judged, (tip_at(), None)]  # nothing is judged a second time in the same build
    assert refs == ["develop", TIP]
    read.answers[tip_at()] = {"object": {"sha": MOVED}}
    assert built.build(read).facts["checks"] == expected


UNREADABLE = GitHubAppError("unavailable", 502)


def test_a_tip_that_does_not_read_at_the_end_holds_the_head(app: Rules) -> None:
    read = head(GONE)
    read.tips["develop"] = [TIP, UNREADABLE]
    with pytest.raises(hubfacts.Moved):
        built.build(read)


def test_the_facts_hold_only_at_the_tip_a_run_was_left_out_at(app: Rules) -> None:
    """Red before: where the platform runs no light checks the facts named no tip, so after a second push that brings
    the workflow back they were decidable until they aged."""
    facts = built.build(head(GONE)).facts
    assert (facts["checks"], facts[hubfacts.BASE_TIP]) == ("success", TIP)
    assert hubfacts.at_tip(facts, built.REPO, TIP)
    assert not hubfacts.at_tip(facts, built.REPO, MOVED)
    facts = built.build(beside_main()).facts
    assert facts[hubfacts.BASE_TIP] == TIP  # the base's, not the one of the default branch
    facts = built.build(head()).facts  # no run left out: nothing to compare, as before
    assert hubfacts.BASE_TIP not in facts
    assert hubfacts.at_tip(facts, built.REPO, MOVED)


@pytest.mark.parametrize("judged", [MOVED, TIP])
def test_where_the_platform_runs_the_checks_one_read_of_the_tip_serves_both(
    monkeypatch: pytest.MonkeyPatch, judged: str
) -> None:
    """The base moved with the same definition, so the aggregate still holds and names the new tip (`BASE_TIP`); the
    runs left out hold only at the tip they were judged at."""
    monkeypatch.setattr("agent_hub.coordinator.light.platform_runs", lambda _repo: True)
    read = head(GONE)
    read.tips["develop"] = [MOVED]

    async def end() -> dict[str, Any]:
        definition = await hubfacts._definition(read, built.REPO, TIP)
        assert definition is not None
        return await hubfacts._still(
            read, built.REPO, NUMBER, pulled(), head=HEAD, base_ref="develop", noticing=(), tip=TIP,
            definition=definition, tips={"develop": judged}, default="develop",
        )  # fmt: skip

    if judged == MOVED:
        assert asyncio.run(end()) == {hubfacts.BASE_TIP: MOVED}
    else:
        with pytest.raises(hubfacts.Moved):
            asyncio.run(end())
    assert read.of_base() == [(tip_at(), None)]


# ------------------------------------------------------------------- the trusted configuration at its own commit


@pytest.mark.parametrize(
    "found",
    [lifecycle(**CONDITIONAL), ValueError("refused by the guard's schema"), UNREADABLE],
    ids=["names it", "refused", "unread"],
)
def test_the_configuration_at_the_tip_decides_not_the_one_by_the_branch_s_name(
    app: Rules, monkeypatch: pytest.MonkeyPatch, found: Any
) -> None:
    """The answer by the name may be up to 30 seconds old (`MEMO_S`)."""
    read = head(GONE)
    refs = configured(monkeypatch, app, {TIP: found})
    known(built.build(read).facts, red=found is not UNREADABLE)  # a file at a commit that is refused stays refused
    assert refs == ["develop", TIP]


OTHER = "6" * 40
"""The tip of a default branch that is not the base."""


def beside_main() -> Noted:
    """The head of `head(GONE)` in a repository whose default branch is `main`, at `OTHER`."""
    read = head(GONE)
    read.pulls = [pulled(base={"ref": "develop", "repo": {"default_branch": "main"}})]
    read.answers[tip_at("main")] = {"object": {"sha": OTHER}}
    return read


def test_the_configuration_of_another_default_branch_is_judged_at_that_branch_s_tip(
    app: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    read, refs = beside_main(), configured(monkeypatch, app, {TIP: lifecycle(**CONDITIONAL)})
    assert built.build(read).facts["checks"] == "success"
    assert refs == ["main", OTHER]
    judged = [(tip_at(), None), (listing_at(), {"ref": TIP}), (compare_at(), None)]
    judged += [(tip_at("main"), None), (listing_at(), {"ref": OTHER})]
    assert read.of_base() == [*judged, (tip_at(), None), (tip_at("main"), None)]


@pytest.mark.parametrize("last", [MOVED, UNREADABLE], ids=["moved", "unread"])
def test_a_default_branch_that_moves_during_the_build_moves_it_as_well(app: Rules, last: str | GitHubAppError) -> None:
    read = beside_main()
    read.tips["main"] = [OTHER, last]
    with pytest.raises(hubfacts.Moved):
        built.build(read)
    assert built.build(read).facts["checks"] == "success"


def test_a_default_branch_whose_tip_does_not_read_leaves_nothing_out(app: Rules) -> None:
    read = beside_main()
    read.tips["main"] = [UNREADABLE]
    known(built.build(read).facts, red=False)


@pytest.mark.parametrize("listing", [[*NAMES, entry(FILE)], [], UNREADABLE], ids=["has it", "empty", "unread"])
def test_a_workflow_another_default_branch_still_has_is_not_deleted(app: Rules, listing: Any) -> None:
    """Red before: only the listing of the base was read, so a workflow of the default branch counted as deleted."""
    read = beside_main()
    read.trees[OTHER] = listing
    known(built.build(read).facts, red=isinstance(listing, list))
    assert of_jobs(read) == []
    read.trees[OTHER] = NAMES
    assert built.build(read).facts["checks"] == "success"


@dataclass
class Delivered(Noted):
    """A read whose deliveries prove the head: without `whole` the build's first answer of the pull request stands for
    the last one (`AppRead.fresh`)."""

    first: dict[str, Any] = field(default_factory=pulled)

    async def fresh(self, path: str, params: Any = None, *, whole: bool = False) -> Any:
        if path == f"/repos/{built.REPO}/pulls/{NUMBER}" and not whole:
            return self.first
        return await self.get(path, params)


@pytest.mark.parametrize("form", [Noted, Delivered], ids=["asked", "proven by the deliveries"])
def test_another_default_branch_during_the_build_leaves_the_decision_to_the_next_build(
    app: Rules, monkeypatch: pytest.MonkeyPatch, form: type[Noted]
) -> None:
    """Red before: the configuration of the old default branch decided, although the last answer named the new one,
    whose configuration requires the workflow."""
    read = form(**vars(head(GONE)))
    configured(monkeypatch, app, {OTHER: lifecycle(**CONDITIONAL)})
    read.answers[tip_at("main")] = {"object": {"sha": OTHER}}
    read.pulls = [pulled(), pulled(base={"ref": "develop", "repo": {"default_branch": "main"}})]
    with pytest.raises(hubfacts.Moved):
        built.build(read)
    assert built.build(read).facts["checks"] == "failure"


def test_a_last_answer_without_a_default_branch_moves_the_build(app: Rules) -> None:
    read = head(GONE)
    read.pulls = [pulled(), pulled(base={"ref": "develop", "repo": {}})]
    with pytest.raises(hubfacts.Moved):
        built.build(read)


def test_a_build_that_left_nothing_out_compares_no_default_branch(app: Rules) -> None:
    read = head()
    read.pulls = [pulled(), pulled(base={"ref": "develop", "repo": {"default_branch": "main"}})]
    assert built.build(read).facts["checks"] == "success"


# ------------------------------------------------------------------------- a `404` at a commit just pushed


@pytest.mark.parametrize("name", [".github/workflows", guard_config.CONFIG_PATH])
def test_a_lagging_404_at_a_fresh_tip_heals_without_a_move_of_it(name: str) -> None:
    """Red before for the listing: its first `404` was kept for good once the commit read, so a finished head stayed
    held until the base moved again. The second one, `DEFINITION_SETTLES_S` later, is final."""
    path, commit = f"/repos/o/r/contents/{name}", f"/repos/o/r/commits/{TIP}"
    answers: dict[str, Any] = {commit: {"sha": TIP}}
    asked: list[str] = []
    clock, kept = [NOW], KeptAnswers()

    async def rest(at: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        asked.append(at)
        if at not in answers:
            raise GitHubAppError("not_found", 404)
        return RestAnswer(answers[at], "")

    def found() -> tuple[hubfacts.Said, list[str]]:
        read = hubfacts.AppRead(cast(Any, SimpleNamespace(rest=rest)), lambda: clock[0], settled=kept)
        faults: list[str] = []
        token = hubfacts.FAULTS.set(faults)
        try:
            if name == guard_config.CONFIG_PATH:
                trusted = partial(guard_config.trusted, read, "o/r")
                return asyncio.run(hubfacts._configured_at(trusted, TIP)), faults
            return asyncio.run(hubfacts._base_workflows(read, "o/r", TIP)), faults
        finally:
            hubfacts.FAULTS.reset(token)

    still = (hubfacts.OPEN, [hubfacts.UNPROVEN])
    assert found() == still  # not remembered, built again at the waits of `told.AGAIN_S`
    assert hubfacts.UNPROVEN in hubfacts.PASSING
    assert found() == still
    assert asked == [path, commit]  # no request while the answer settles
    clock[0] += timedelta(seconds=hubfacts.DEFINITION_SETTLES_S)
    if name == guard_config.CONFIG_PATH:
        for _ in range(2):
            assert found() == (frozenset[str](), [])  # said twice: the repository has none
    else:
        answers[path] = NAMES
        for _ in range(2):
            assert found() == (frozenset(f"{DIRECTORY}{one}" for one in PRESENT), [])
    assert asked == [path, commit, path]


# ------------------------------------------------------------------ one judgement of the comparison for both readers


ADDED = {"filename": GONE, "status": "added", "additions": 4, "deletions": 0}


def recorded(base: str, **change: Any) -> dict[str, Any]:
    """The pull request whose `base.sha` GitHub records as `base`, so its files come from the comparison with it."""
    named = {"ref": "develop", "sha": base, "repo": {"full_name": "O/R", "default_branch": "develop"}}
    return pulled(base=named, **change)


def one_pass(read: Noted, kept: KeptAnswers, now: datetime = NOW) -> tuple[dict[str, Any], list[str]]:
    """The facts of a build in a pass of its own at `now`, over the answers the passes before it `kept`, and its
    faults."""
    faults: list[str] = []
    token = hubfacts.FAULTS.set(faults)
    try:
        app = hubfacts.AppRead(cast(Any, Paged(read)), lambda: now, settled=kept)
        return asyncio.run(hubfacts.build(app, built.REPO, NUMBER, protected=(), now=NOW)).facts, faults
    finally:
        hubfacts.FAULTS.reset(token)


def compared(read: Noted) -> int:
    """How often GitHub was asked for the comparison of the tip with the head."""
    return read.of_base().count((compare_at(), None))


@pytest.mark.parametrize(
    "bases",
    [(TIP, TIP), (OTHER, TIP), (TIP, OTHER)],
    ids=["at the tip", "the rule reads first", "the list reads first"],
)
def test_a_comparison_that_lacks_the_workflow_the_pull_request_adds_hides_no_check(
    app: Rules, bases: tuple[str, str]
) -> None:
    """Red before where `base.sha` is the tip: the build's own list refused the comparison and named the workflow, and
    `_changed_at` took the same kept answer, so `checks` was `success` by the other green checks."""
    read, kept = head(GONE), KeptAnswers()
    read.answers[f"/repos/{built.REPO}/pulls/{NUMBER}/files"] = [*FILES, ADDED]
    for number, base in enumerate(bases, start=1):
        read.pulls = [recorded(base, changed_files=3, additions=7)]
        facts, faults = one_pass(read, kept)
        assert (facts["checks"], facts["changes_workflows"]) == ("failure", True)
        assert hubfacts.UNFIT in faults
        assert (f"one:{compare_at()}", ()) not in kept
        assert compared(read) == number  # one request for each build, never two
    read.answers[compare_at()] = {"files": [*FILES, ADDED]}
    for _ in range(2):  # the whole answer names the workflow and is kept
        facts, faults = one_pass(read, kept)
        assert facts["checks"] == "failure"
        assert hubfacts.UNFIT not in faults
    assert compared(read) == 3


@pytest.mark.parametrize("base", [TIP, OTHER], ids=["at the tip", "behind the tip"])
@pytest.mark.parametrize(
    "answer",
    [
        GitHubAppError("not_found", 404),
        {"status": "ahead"},
        {"files": [FILES[0]]},
        {"files": [{**FILES[0], "additions": 4}, FILES[1]]},
        {"files": [FILES[0], {**FILES[1], "status": "moved"}]},
        {"files": [FILES[0], {"filename": "b.md", "status": "renamed"}]},
        {"files": [FILES[0], None]},
    ],
    ids=["404", "no files", "a file less", "other lines", "unknown state", "rename without its old name", "no object"],
)
def test_an_answer_that_proves_nothing_is_asked_again_by_the_next_build(app: Rules, answer: Any, base: str) -> None:
    """Red before: a list that fits no figures passed, one out of form was kept for its two commits and held the head
    until one of them moved, and a `404` noted no fault, so the build could be renewed for an hour."""
    read, kept = head(GONE), KeptAnswers()
    read.pulls = [recorded(base)]
    whole, read.answers[compare_at()] = read.answers[compare_at()], answer
    facts, faults = one_pass(read, kept)
    assert facts["checks"] == "failure"
    assert hubfacts.UNFIT in faults
    assert hubfacts.UNFIT in hubfacts.PASSING  # built again at the waits of `told.AGAIN_S`
    read.answers[compare_at()] = whole
    facts, faults = one_pass(read, kept)
    assert facts["checks"] == "success"
    assert hubfacts.UNFIT not in faults
    asked = compared(read)
    assert one_pass(read, kept)[0]["checks"] == "success"
    assert compared(read) == asked  # what fits is kept


@pytest.mark.parametrize("count", [hubfacts.COMPARE_FILES, hubfacts.COMPARE_FILES + 1])
def test_a_pull_request_of_a_full_page_stays_held_without_a_comparison(app: Rules, count: int) -> None:
    """Its page could not be used, so no build asks for it or for anything else that could not leave the run out without
    it, and none is repeated for an answer that cannot change."""
    read = head(GONE)
    read.pulls = [pulled(changed_files=count)]
    faults: list[str] = []
    token = hubfacts.FAULTS.set(faults)
    try:
        known(built.build(read).facts, red=True)  # no later build reads it either, so the task is told of the check
    finally:
        hubfacts.FAULTS.reset(token)
    assert read.of_base() == []
    assert faults == []


@pytest.mark.parametrize("change", [{"changed_files": True}, {"additions": None}, {"deletions": True}])
def test_figures_out_of_form_prove_no_comparison(change: dict[str, Any]) -> None:
    figures = {"changed_files": 1, "additions": 3, "deletions": 1}
    assert hubfacts._file_facts([FILES[0]], figures) is not None
    assert hubfacts._file_facts([FILES[0]], {**figures, **change}) is None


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
        CONDITIONAL,
        # the condition does not hold for this pull request
        {"conditional_workflows": [{"workflow": GONE, "base_branches": ["main"], "labels_any": ["other"]}]},
        {"light_workflows": [PR_YML, GONE]},
        {"required_checks": {**LIFECYCLE["required_checks"], GONE: ["cancel older run"]}},
    ],
    ids=["required", "conditional", "conditional elsewhere", "light", "with required checks"],
)
def test_a_workflow_the_trusted_configuration_names_always_counts(app: Rules, named: dict[str, Any]) -> None:
    app.config = lifecycle(**named)
    read = head(GONE)
    assert built.build(read).facts["checks"] == "failure"
    assert read.of_base() == []


def as_release(read: Noted) -> None:
    """The pull request is the governed release, the only one that keeps `ignored_checks`."""
    read.answers[f"/repos/{built.REPO}/rules/branches/main"] = []
    read.answers[tip_at("main")] = {"object": {"sha": TIP}}
    source = {"sha": HEAD, "ref": "staging", "repo": {"full_name": "DFXswiss/agent"}}
    read.pulls = [pulled(head=source, base={"ref": "main", "repo": {"default_branch": "develop"}})]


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


# ------------------------------------------------------------------ a skipped check run that is no job of the run


@pytest.mark.parametrize("release", [False, True], ids=["feature", "release"])
def test_a_skipped_check_run_another_workflow_wrote_is_never_hidden(
    app: Rules, monkeypatch: pytest.MonkeyPatch, release: bool
) -> None:
    """The suite of the deleted canceller is the only one of GitHub Actions on the head, so GitHub adds the check run a
    workflow writes from elsewhere to it and lists it among the jobs of its run. Red before: all check runs of the
    suite were skipped, so it was left out, and `checks` was `success`."""
    if release:
        monkeypatch.setattr(built, "REPO", "dfxswiss/agent")
    read, root = head(GONE), f"/repos/{built.REPO}"
    read.answers[f"{root}/commits/{HEAD}/check-runs"]["check_runs"].append(run_("deployed", "skipped", 100, ident=300))
    read.answers[f"{root}/check-runs/300/annotations"] = []
    if release:
        as_release(read)
    for listed in ([job(100, 1100), written(300, 1100)], [job(100, 1100)]):  # the list may be of before it was written
        read.answers[jobs_at(1100)] = {"total_count": len(listed), "jobs": listed}
        facts = built.build(read).facts
        assert facts["checks"] == "failure"
        assert checks.IGNORED not in facts
        assert facts["check_details"]["helpers"] == []


NO_JOBS: dict[str, Any] = {
    "written with a token": jobs_of(written(100, 1100)),
    "written beside the job": jobs_of(job(100, 1100), written(300, 1100)),
    "another check run": jobs_of(job(101, 1100)),
    "the address of another job": jobs_of(job(100, 1100, html_url=job(101, 1100)["html_url"])),
    "the address of another run": jobs_of(job(100, 1100, html_url=job(100, 1101)["html_url"])),
    "the address in another repository": jobs_of(
        job(100, 1100, html_url="https://github.com/o/fork/actions/runs/1100/job/100")
    ),
    "another host": jobs_of(job(100, 1100, html_url="https://example.com/o/r/actions/runs/1100/job/100")),
    "a longer address": jobs_of(job(100, 1100, html_url=f"{job(100, 1100)['html_url']}?x")),
    "no address": jobs_of(job(100, 1100, html_url=None)),
    "a job of another run": jobs_of(job(100, 1100, run_id=1101)),
    "a job of another attempt": jobs_of(job(100, 1100, run_attempt=2)),
    "a job that failed": jobs_of(job(100, 1100, "failure")),
    "a job that runs": jobs_of(job(100, 1100, None)),
    "an ID out of form": jobs_of(job(100, 1100, id="100")),
    "an entry out of form": {"total_count": 1, "jobs": [job(100, 1100), None]},
    "a job more than listed": {**jobs_of(job(100, 1100)), "total_count": 101},  # red before, like the next two
    "no count": {"jobs": [job(100, 1100)]},
    "a count out of form": {**jobs_of(job(100, 1100)), "total_count": True},
    "no job": jobs_of(),
    "no list": {"total_count": 0, "jobs": None},
    "no object": [],
    "it does not read": GitHubAppError("unavailable", 502),
    "it is not found": GitHubAppError("not_found", 404),
}
"""Answers for the jobs of the run 1100 that do not prove the check run 100 to be one of them."""
JOBS_UNREAD = {
    "no address",
    "a job that runs",
    "an ID out of form",
    "an entry out of form",
    "a job more than listed",
    "no count",
    "a count out of form",
    "no list",
    "no object",
    "it does not read",
    "it is not found",
}
"""Those of `NO_JOBS` that say nothing of the check run; every other one names something else in its place."""
FULL = {"total_count": 101, "jobs": [job(at, 1100) for at in range(1, 101)]}
"""A whole page of skipped jobs of a run with one more, which no build reads."""


@pytest.mark.parametrize("name", NO_JOBS)
def test_a_check_run_not_proven_to_be_a_job_of_the_run_stays_a_check(app: Rules, name: str) -> None:
    """Red before for every one of them: the jobs were not read. The answer is asked again by the next build and kept
    once it proves the job."""
    read, kept, path = head(GONE), KeptAnswers(), jobs_at(1100)
    whole, read.answers[path] = read.answers[path], NO_JOBS[name]
    for number in (1, 2):
        facts, faults = one_pass(read, kept)
        known(facts, red=name not in JOBS_UNREAD)
        assert hubfacts.UNFIT in faults
        assert of_jobs(read) == [(path, {"per_page": 100})] * number  # one for each build, also where it fails
    read.answers[path] = whole
    for _ in range(2):
        facts, faults = one_pass(read, kept)
        assert facts["checks"] == "success"
        assert hubfacts.UNFIT not in faults
    assert len(of_jobs(read)) == 3  # one more for the answer that proves the job, none for the build after it


def test_each_attempt_of_a_run_is_asked_once_however_often_the_lists_name_it() -> None:
    """Red before: one request for each time a list named the run."""
    read, run = head(), workflow(GONE, 9)
    read.answers[jobs_at(2000)] = jobs_of()
    assert left_out(read, run, run, {**run, "id": 2000}) == frozenset({9})
    assert of_jobs(read) == [(jobs_at(1009), {"per_page": 100}), (jobs_at(2000), {"per_page": 100})]


@pytest.mark.parametrize("name", sorted(NO_JOBS.keys() - {"another check run", "no job"}))
def test_the_jobs_of_one_run_never_hide_the_unproven_list_of_another(name: str) -> None:
    """Two workflow runs of one suite. Red before: the valid list of the first named every check run, so what the
    second one's answer did not say was lost. Only a list that says nothing can still prove the job (`OPEN`)."""
    read, run = head(), workflow(GONE, 9)
    read.answers[jobs_at(1100)] = NO_JOBS[name]
    for flows in ((run, {**run, "id": 1100}), ({**run, "id": 1100}, run)):
        found = left_of(read, *flows)
        assert (found.deleted, found.unsure) == (frozenset(), frozenset({9} if name in JOBS_UNREAD else ()))
    read.answers[jobs_at(1100)] = jobs_of(job(12, 1100))
    assert left_out(read, run, {**run, "id": 1100}) == frozenset({9})


def test_a_run_with_more_jobs_than_one_page_is_a_check_for_good(app: Rules) -> None:
    """Red before (#5589): its page is never whole, so the head was told as unread for ever."""
    read = head(GONE)
    read.answers[jobs_at(1100)] = FULL
    known(one_pass(read, KeptAnswers())[0], red=True)


@pytest.mark.parametrize("change", [{"id": 0}, {"id": None}, {"run_attempt": 0}, {"run_attempt": None}])
def test_a_workflow_run_without_an_id_or_attempt_in_form_proves_no_job(change: dict[str, Any]) -> None:
    """Nor is it unread, red before (#5589): there is no list to read."""
    read = head()
    found = left_of(read, {**workflow(GONE, 9), **change})
    assert (found.deleted, found.unsure) == (frozenset(), frozenset())
    assert of_jobs(read) == []
    # nor does it beside a run of the suite whose jobs read; red before
    assert left_out(head(), workflow(GONE, 9), {**workflow(GONE, 9), **change}) == frozenset()


def test_a_re_run_is_judged_by_the_jobs_of_its_last_attempt() -> None:
    read, again = head(), {**workflow(GONE, 9), "run_attempt": 2}
    read.answers[jobs_at(1009, 2)] = jobs_of(job(11, 1009, run_attempt=2))
    assert left_out(read, again) == frozenset({9})
    assert of_jobs(read) == [(jobs_at(1009, 2), {"per_page": 100})]


def test_the_jobs_of_a_skipped_run_are_asked_ahead_for_no_other_pull_request(app: Rules) -> None:
    ask, light = hubfacts.Ask("one", jobs_at(1100), (("per_page", 100),)), hubfacts.Ask("one", "/repos/o/r")
    hubfacts.learn("o/r", NUMBER, pulled(), [ask, light])
    assert hubfacts.SHAPES["o/r"] == (light,)
    assert hubfacts._fixed(jobs_at(1100), (("per_page", "100"),))
    assert not hubfacts._fixed(jobs_at(1100), ())  # the read of `heavyrows`, asked of GitHub as before


RUNS = f"/repos/{built.REPO}/actions/runs"


def after_the_last(read: Noted) -> tuple[str, set[str]]:
    """One pass over `read` through the hub's own `AppRead`: what the build before taught is asked ahead (`warm`), then
    the head is built and teaches the next. `checks`, and which of the workflow runs and the base's tip was asked."""
    github = FakeApp({**read.answers, f"/repos/{built.REPO}/pulls/{NUMBER}": read.pulls[0]})
    for path, text in read.files.items():
        content = {"content": base64.b64encode(str(text).encode()).decode()}
        github.answers[f"/repos/{built.REPO}/contents/{path}"] = content
    for answer in github.answers.values():
        for key in ("check_runs", "workflow_runs"):
            if isinstance(answer, dict) and key in answer:
                answer["total_count"] = len(answer[key])  # a list without it counts as cut (`hubfacts.Cut`)
    facts = told.build(github)[0].facts
    return facts["checks"], {path for path, _ in github.calls} & {RUNS, tip_at()}


def test_a_skipped_run_teaches_the_next_build_no_read(app: Rules) -> None:
    """Red before: the workflow runs and the tip, asked only for the skipped run, were asked ahead for the next head and
    its merge commit too, which has none."""
    app.config = {name: value for name, value in built.CONFIG.items() if name != "lifecycle"}
    for _ in range(2):
        assert after_the_last(head(GONE)) == ("success", {RUNS, tip_at()})
        assert after_the_last(head()) == ("success", set())
    app.config = {**built.CONFIG, "lifecycle": LIFECYCLE}  # names a workflow: every head needs the runs, none the tip
    assert after_the_last(head(GONE)) == ("success", {RUNS, tip_at()})
    assert RUNS in {ask.path for ask in hubfacts.SHAPES[built.REPO]}
    assert after_the_last(head()) == ("success", {RUNS})


@pytest.mark.parametrize("order", [(True, False), (False, True)], ids=["skipped run first", "skipped run last"])
def test_a_read_every_head_needs_is_learned_whoever_asked_it_first(order: tuple[bool, ...]) -> None:
    asks: dict[hubfacts.Ask, None] = {}
    token = hubfacts.ASKS.set(asks)
    try:
        for alone in order:
            with hubfacts._only_here(alone):
                hubfacts._note(hubfacts.Ask("one", tip_at()))
    finally:
        hubfacts.ASKS.reset(token)
    hubfacts.learn(built.REPO, NUMBER, pulled(), asks)
    assert hubfacts.SHAPES[built.REPO] == (hubfacts.Ask("one", tip_at()),)


# ----------------------------------------------------------------------- a check suite that is there but out of form


ODD_SUITES: tuple[Any, ...] = ({"id": 0}, {"id": -1}, {"id": "7"}, {"id": True}, {"id": 1.0}, {"id": 2**63}, "7", 7, [])


@pytest.mark.parametrize("suite", ODD_SUITES, ids=repr)
@pytest.mark.parametrize("name", ["nothing to run", "cancel / nothing to run"])
def test_a_check_suite_out_of_form_is_no_absent_one(app: Rules, name: str, suite: Any) -> None:
    """The exception for the skipped job of the cancellers is for a check run GitHub names no suite of. Red before: the
    out-of-form one counted as none, so the run was left out and `checks` was `success`."""
    read = head()
    runs = read.answers[f"/repos/{built.REPO}/commits/{HEAD}/check-runs"]["check_runs"]
    runs.append({**run_(name, "skipped", ident=300), "check_suite": suite})
    read.answers[f"/repos/{built.REPO}/check-runs/300/annotations"] = []
    facts = built.build(read).facts
    assert (facts["checks"], facts["check_details"]["helpers"]) == ("failure", [])
    assert read.of_base() == []


@pytest.mark.parametrize("suite", [None, {}, {"id": None}], ids=repr)
def test_a_check_run_github_names_no_suite_of_keeps_the_exception(app: Rules, suite: Any) -> None:
    read = head()
    runs = read.answers[f"/repos/{built.REPO}/commits/{HEAD}/check-runs"]["check_runs"]
    runs.append({**run_("nothing to run", "skipped", ident=300), "check_suite": suite})
    read.answers[f"/repos/{built.REPO}/check-runs/300/annotations"] = []
    assert built.build(read).facts["checks"] == "success"


@pytest.mark.parametrize("ident", [None, 0, -1, "7", 2**63])
def test_a_run_whose_id_does_not_read_is_never_hidden_by_an_older_green_one(ident: Any) -> None:
    """Of the App's own runs of one name, and of two workflow runs of the same second, the newest by ID decides."""
    failed = {**hubfacts._runs_in([run_("agent/migrations", "failure", ident=ident)])[0], checks.OWN: True}
    green = {**hubfacts._runs_in([run_("agent/migrations", ident=9)])[0], checks.OWN: True}
    assert failed["id"] is None
    for runs in ([failed, green], [green, failed]):
        assert checks.with_own_run("agent/migrations", runs, [])[0]["state"] == "failure"
        assert not asyncio.run(hubfacts._own_success(head(), built.REPO, HEAD, "agent/migrations", runs))
    other = [{**failed, "conclusion": "success"}, {**green, "conclusion": "failure"}]  # nor does it hide a known one
    assert checks.with_own_run("agent/migrations", other, [])[0]["state"] == "failure"
    read = head()
    flows = [{**workflow(PR_YML, 1, "failure"), "id": ident}, workflow(PR_YML, 1, "success")]
    read.answers[f"/repos/{built.REPO}/actions/runs"] = {"workflow_runs": flows}
    listed = asyncio.run(hubfacts.workflow_runs(read, built.REPO, HEAD, NUMBER))
    assert checks.workflows_state((PR_YML,), listed) == "failure"


@pytest.mark.parametrize("turn", [1, -1], ids=["as listed", "turned"])
@pytest.mark.parametrize(
    ("first", "second", "state"),
    [
        (("failure", 5), (None, None), "failure"),
        (("failure", 5), ("success", None), "failure"),
        (("success", 5), (None, None), "pending"),
        (("failure", None), ("success", None), "failure"),
        ((None, None), ("success", None), "pending"),
        (("success", 5), ("success", None), "success"),
    ],
)
def test_the_worst_of_two_workflow_runs_no_order_tells_apart_decides(
    first: tuple[str | None, int | None], second: tuple[str | None, int | None], state: str, turn: int
) -> None:
    """Two runs of one workflow in the same second, one of them or both without an ID: none replaces the other."""
    read = head()
    flows = [{**workflow(PR_YML, 1, conclusion), "id": ident} for conclusion, ident in (first, second)]
    read.answers[f"/repos/{built.REPO}/actions/runs"] = {"workflow_runs": flows[::turn]}
    listed = asyncio.run(hubfacts.workflow_runs(read, built.REPO, HEAD, NUMBER))
    assert checks.workflows_state((PR_YML,), listed) == state


def test_a_budget_that_holds_the_reader_holds_the_build(app: Rules) -> None:
    paths: list[Callable[[], str]] = [listing_at, lambda: jobs_at(1100)]
    for path in paths:
        read = head(GONE)
        fails(path, "rate_limited", 403)(read)
        with pytest.raises(GitHubAppError, match="rate_limited"):
            built.build(read)


@pytest.mark.parametrize("suite", [None, 0, -1, "9", 2**63])
def test_beside_a_workflow_run_of_an_unknown_suite_every_skipped_one_stays_a_check(suite: Any) -> None:
    """It may be one of any suite, and GitHub's answer did read: no later build finds another suite there, so the run is
    told as a failure; red before (#5589). Nothing is asked for it."""
    read, odd = head(), {**workflow(GONE, None), "check_suite_id": suite}
    found = left_of(read, workflow(GONE, 9), odd)
    assert (found.deleted, found.unsure, read.of_base()) == (frozenset(), frozenset(), [])


def left_out(read: Noted, *flows: dict[str, Any], **change: Any) -> frozenset[int]:
    """The suites `_left_out` leaves out of these workflow runs (`left_of`)."""
    return left_of(read, *flows, **change).deleted


def left_of(read: Noted, *flows: dict[str, Any], **change: Any) -> hubfacts.LeftOut:
    """`_left_out` of these workflow runs as the build reads them, each suite with one skipped check run, which is the
    one job of its run where `read` does not say otherwise."""
    read.answers[f"/repos/{built.REPO}/actions/runs"] = {"workflow_runs": list(flows)}
    for one in flows:
        read.answers.setdefault(jobs_at(one["id"]), jobs_of(job(11, one["id"])))

    async def trusted(_ref: str) -> dict[str, Any]:
        return {"lifecycle": LIFECYCLE}

    async def run() -> hubfacts.LeftOut:
        runs, others = await hubfacts._commit_runs(read, built.REPO, HEAD, NUMBER)
        named: dict[str, Any] = {
            "tip": None,
            "ignored": frozenset(),
            "check_runs": hubfacts._runs_in(run_("job", "skipped", one["check_suite_id"]) for one in flows),
            **change,
        }
        found = await hubfacts._left_out(
            read, built.REPO, HEAD, pull=pulled(), base_ref="develop", default="develop",
            config={"lifecycle": LIFECYCLE}, trusted=trusted, runs=[*runs, *others], **named,
        )  # fmt: skip
        assert found.tips == ({"develop": TIP} if found.deleted else {})  # named only for a deleted workflow
        return found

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
    assert left_out(read, run) == frozenset()
    assert read.of_base() == []


@pytest.mark.parametrize("name", ["heavy cancel.yml", "cancel (old).yaml", "a+b, c.yml"])
def test_a_deleted_workflow_with_a_space_in_its_name_is_left_out(name: str) -> None:
    """Red before: its path was no workflow file by the configuration's narrower form, so the head stayed held."""
    read = head()
    assert left_out(read, workflow(f"{DIRECTORY}{name}", 9)) == frozenset({9})
    lists(*NAMES, entry(name))(read)
    assert left_out(read, workflow(f"{DIRECTORY}{name}", 9)) == frozenset()  # the base still has it


@pytest.mark.parametrize(
    "name",
    ["heavy%20cancel.yml", "l\u00f6schen.yml", "x.yml@main", "x@main.yml", "@x.yml", "x.yml/", "x.md", ".yml"],
)
def test_a_path_that_may_be_another_way_to_write_a_listed_one_counts(name: str) -> None:
    """Red before for an `@` in front of the ending."""
    read = head()
    assert left_out(read, workflow(f"{DIRECTORY}{name}", 9)) == frozenset()
    assert read.of_base() == []


ODD_PATHS = ("./x.yml", "/x.yml", "a//x.yml", "a/../x.yml", "a/.", "a\\x.yml", "a\nx.yml", "\x00", ".", "", None, 5)
ODD_IDS = (0, -1, True, "7", None, 1.0, 2**63)
ODD_COUNTS = (-1, True, "3", None, 3.0)
ODD = [
    *(("path", value) for value in ODD_PATHS),
    *(("id", value) for value in ODD_IDS),
    *(("count", value) for value in ODD_COUNTS),
]
"""Values that are no path, no ID and no number as GitHub names them."""


@pytest.mark.parametrize(("kind", "value"), ODD, ids=[f"{kind} {value!r}" for kind, value in ODD])
def test_a_value_out_of_form_leaves_nothing_out(kind: str, value: Any) -> None:
    """Every place `_left_out` takes a path, an ID or a number from. Red before for the paths of the comparison and for
    the IDs 0, -1 and 2**63, which tied a check run to the run of a deleted workflow, and for the negative number."""
    figures: dict[str, Any] = {"changed_files": 2, "additions": 3, "deletions": 1}
    if kind == "path":
        for item in (
            {"filename": value, "status": "added"},
            {"filename": "d.md", "status": "renamed", "previous_filename": value},
        ):
            assert hubfacts._file_facts([FILES[0], item], figures) is None
        read = head()
        lists(*NAMES, {"name": value, "path": f"{DIRECTORY}{value}"})(read)
        assert asyncio.run(hubfacts._base_workflows(read, built.REPO, TIP)) == hubfacts.NEVER
        assert left_out(head(), {**workflow(GONE, 9), "path": value}) == frozenset()
    elif kind == "id":
        odd = {**workflow(GONE, 9), "check_suite_id": value}
        assert left_out(head(), odd) == frozenset()
        assert left_out(head(), workflow(CANCELLERS[0], 6), odd) == frozenset()  # it may be one of the suite 6
        alone = hubfacts._runs_in([run_("job", "skipped", value)])
        assert left_out(head(), workflow(GONE, 9), check_runs=alone) == frozenset()
        assert not hubfacts._all_given([{"id": 1}, {"id": value}], [2])
    else:
        item = {**FILES[0], "additions": value}
        assert hubfacts._file_facts([item, FILES[1]], {**figures, "additions": value}) is None
        assert hubfacts._file_facts([FILES[0], FILES[1]], {**figures, "changed_files": value}) is None
        assert not hubfacts._all_given([{"id": 1}], [value])


@pytest.mark.parametrize("path", ["a.md", ".github/x.yml", "..a/b..", "a b/\u00e4.md", "...", GONE])
def test_an_ordinary_path_is_in_form(path: str) -> None:
    files = [FILES[0], {"filename": path, "status": "added"}]
    assert hubfacts._file_facts(files, {"changed_files": 2, "additions": 3, "deletions": 1}) is not None


def test_the_ignored_workflows_are_not_judged_beside_a_deleted_one() -> None:
    read, ignored = head(), LIFECYCLE["ignored_workflows"][0]
    assert left_out(read, workflow(ignored, 5), ignored=frozenset({5})) == frozenset()
    assert read.of_base() == []  # they are left out already, so nothing is asked for them
    flows = [workflow(ignored, 5, "failure"), workflow(GONE, 6), workflow(PR_YML, 7)]
    assert left_out(read, *flows, ignored=frozenset({5}), tip=TIP) == frozenset({6})
    assert read.of_base() == [(listing_at(), {"ref": TIP}), (compare_at(), None)]  # the build knew the tip already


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
    found = left_out(read, workflow(GONE, 6), other)
    assert found == (frozenset({6}) if left else frozenset())


def test_a_suite_without_a_listed_check_run_counts() -> None:
    read = head()
    assert left_out(read, workflow(GONE, 6), check_runs=[]) == frozenset()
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


def test_the_release_gets_the_skipped_runs_apart_from_the_ignored_ones(
    app: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the run and its suite stood among those of the ignored workflows, which the release leaves out
    whatever its own rows say (`release.exception._dropped`)."""
    monkeypatch.setattr(built, "REPO", "dfxswiss/agent")
    read = head(LIFECYCLE["ignored_workflows"][0], GONE)
    as_release(read)
    facts = built.build(read).facts
    assert facts["checks"] == "success"
    assert facts[checks.IGNORED] == {"runs": [100], "suites": [100], "red_checks": False, "skipped": [101]}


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


def test_a_head_costs_one_comparison_for_each_commit_of_the_base() -> None:
    github, cache = GitHub(requests.world()), KeptAnswers()
    for base in (requests.BASE, requests.BASE, NEXT):
        github.world.answers[f"/repos/{requests.REPO}/compare/{base}...{requests.HEAD}"] = {"files": FILES}
        read = requests.reader(github, cache)
        found = asyncio.run(hubfacts._changed_at(read, requests.STORED, base, requests.HEAD, pulled()))
        assert found == frozenset({"src/a.py", "b.md", "c.md"})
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
    # the listing of a default branch that is not the base stands on its own proven tip; red before, so a head whose
    # build read it was built in full each time
    job = cast(hubfacts._Job, SimpleNamespace(held=held, tips={"develop": MOVED, "main": TIP}))
    assert hubfacts._covers(read, ask, job, "develop", None, default="main") == {"main": TIP}
    assert hubfacts._covers(read, ask, job, "develop", None, default="other") is None
    elsewhere = hubfacts.Ask("one", path, (("ref", OTHER),))
    assert hubfacts._covers(read, elsewhere, job, "develop", None, default="main") is None
    assert not hubfacts._defined(held, path, (("ref", "develop"),))


# ------------------------------------------------------------------------ a base that deletes a workflow, no push


SKIPPED = mirror.run(30, "completed", 4, conclusion="skipped", name="cancel older run", suite=730)
OLDER = State(
    runs=[*GREEN, SKIPPED],
    flows=[DONE, flow(1, "completed", 4, conclusion="skipped", suite=730, run_id=930, path=GONE)],
)
"""A finished head of a branch that still has the canceller."""
CANCELLED_JOBS = f"/repos/{requests.REPO}/actions/runs/930/attempts/1/jobs"
"""The jobs of its run: the hub's own rows, which answer the lists of the head here, hold no address of a check run."""
CLEAN = {
    "review1_on_head": True,
    "review1_result": "no_defect",
    "review2_on_head": True,
    "review2_result": "no_defect",
}


def base_has(lane: Lane, tip: str, *names: str) -> None:
    """The base stands at `tip` with these workflows; the default branch, `main`, keeps its tip and configuration and
    has the same workflows, as the answer of the listing is one for every commit."""
    world, root = lane.github.world, f"/repos/{requests.REPO}"
    world.answers[f"{root}/git/ref/heads/develop"] = {"object": {"sha": tip}}
    world.answers[f"{root}/git/ref/heads/main"] = {"object": {"sha": OTHER}}
    world.answers[f"{requests.ROOT}/.github/workflows"] = [entry(name) for name in names]
    world.answers[f"{root}/compare/{tip}...{requests.HEAD}"] = world.answers[requests.COMPARE]
    config = guard_config.CONFIG_PATH
    world.files[(config, OTHER)] = world.files[(config, "main")]
    address = f"https://github.com/{requests.REPO}/actions/runs/930/job/30"
    world.answers[CANCELLED_JOBS] = jobs_of(job(30, 930, html_url=address))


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
    lane.github.spent()
    assert lane.build() > 0
    assert lane.kept()[0]["checks"] == "success"
    assert lane.github.spent().count(CANCELLED_JOBS) == 1


def test_a_build_that_listed_the_default_branch_s_workflows_is_remembered_until_that_branch_moves(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: its listing at the tip of `main`, which is not the base, stood on nothing, so the finished head was
    built in full at every due time."""
    lane = held_lane(stored, monkeypatch, current=True)
    deleted(lane)
    for name, tip in (("develop", NEXT), ("main", OTHER)):
        lane.branch(name, tip)
    for _ in range(3):  # the first builds ask before the tips settled
        lane.due()
        lane.build()
    assert lane.kept()[0]["checks"] == "success"
    lane.due()
    assert lane.build() == 0
    lane.branch("main", MOVED)
    lane.due()
    assert lane.build() > 0


def test_a_check_run_written_into_the_suite_holds_a_head_the_hub_s_rows_answer(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the rows show a skipped check run of the suite and nothing that tells it from a job."""
    lane = held_lane(stored, monkeypatch, current=True)
    deleted(lane)
    address = f"https://github.com/{requests.REPO}/runs/30"
    lane.github.world.answers[CANCELLED_JOBS] = jobs_of(job(30, 930, html_url=address))
    assert lane.build() > 0
    assert lane.kept()[0]["checks"] == "failure"


@pytest.mark.parametrize("answer", [{"status": "ahead", "files": []}, None], ids=["incomplete", "404"])
def test_a_head_held_by_an_unfit_comparison_is_never_renewed_without_a_build(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None
) -> None:
    """The head is built again soon after (`told.AGAIN_S`, bounded there) and at each later due time, one comparison
    each. Red before: the incomplete answer passed, and after the `404` the facts were renewed for up to an hour."""
    lane, key = held_lane(stored, monkeypatch, current=True), (stored.repo, requests.NUMBER)
    deleted(lane)
    path, answers = f"/repos/{requests.REPO}/compare/{NEXT}...{requests.HEAD}", lane.github.world.answers
    whole = answers.pop(path)
    if answer is not None:
        answers[path] = answer
    lane.github.spent()
    for _ in range(3):
        assert lane.build() > 0
        assert lane.kept()[0]["checks"] == "failure"
        assert lane.github.spent().count(path) == 1
        assert unchanged.UNCHANGED.of(key) is None
        assert key in TOLD.asked()
        lane.due()
    answers[path] = whole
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
