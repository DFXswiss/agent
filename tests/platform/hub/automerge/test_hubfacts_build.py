"""The hub's build of the facts of auto-merge of one head (`hubfacts.build`, ADR-1316 P5), step by step as the
device's `read_facts` read them, with every failing value - GitHub as an in-memory read (`Answers`), the rule modules
of the other pieces of P5 as stand-ins of their interface (`agent_hub.automerge.rules.__init__`; their own parity tests
cover them)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import declared, hubfacts
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import checks
from agent_hub.prflow import plan as prflow_plan
from agent_hub.pulls.github_app import GitHubAppError

REPO = "o/r"
NUMBER = 7
HEAD = "a" * 40
MERGE = "b" * 40
NOW = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)


@dataclass
class Answers:
    """GitHub as the rule modules read it (`rules.read.GitHubRead`): answers by path, a failure where it is an
    exception; `pulls` answers the pull request one read after the other."""

    answers: dict[str, Any] = field(default_factory=dict)
    files: dict[str, Any] = field(default_factory=dict)
    pulls: list[dict[str, Any]] = field(default_factory=list)

    def _found(self, path: str) -> Any:
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return found

    async def get(self, path: str, params: Any = None) -> Any:
        if path == f"/repos/{REPO}/pulls/{NUMBER}":
            return self.pulls.pop(0) if len(self.pulls) > 1 else self.pulls[0]
        return self._found(path)

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        found = self._found(path)
        return found[key] if key is not None else found

    async def file(self, repo: str, path: str, ref: str) -> Any:
        found = self.files.get(path)
        if isinstance(found, Exception):
            raise found
        return found


def pull(**change: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "state": "open",
        "merged": False,
        "draft": False,
        "mergeable": True,
        "mergeable_state": "clean",
        "changed_files": 2,
        "merge_commit_sha": MERGE,
        "labels": [{"name": "web"}],
        "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "O/R"}},
        "base": {"ref": "develop", "repo": {"default_branch": "develop"}},
    }
    found.update(change)
    return found


def run_(
    name: str, conclusion: str = "success", suite: int | None = 1, status: str = "completed", ident: int = 11
) -> dict[str, Any]:
    app = {"id": 15368, "slug": "github-actions"}
    ended = {"status": status, "conclusion": conclusion}
    return {"id": ident, "name": name, **ended, "check_suite": {"id": suite}, "app": app}


def world() -> Answers:
    base = f"/repos/{REPO}"
    return Answers(
        answers={
            f"{base}/pulls/{NUMBER}/files": [{"filename": "src/a.py"},
                                             {"filename": "b.md", "previous_filename": "c.md"}],
            f"{base}/commits/{HEAD}/check-runs": {"check_runs": [run_("check")]},
            f"{base}/commits/{HEAD}/status": {"statuses": [{"context": "agent/migrations", "state": "success"}],
                                               "total_count": 1},
            f"{base}/commits/{MERGE}/check-runs": {"check_runs": [run_("lint", suite=None)]},
            f"{base}/commits/{MERGE}/status": {"statuses": [], "total_count": 0},
            f"{base}/actions/runs": {"workflow_runs": [
                {"id": 1, "path": ".github/workflows/check.yml", "status": "completed", "conclusion": "success",
                 "created_at": "2026-12-15T10:00:00Z", "check_suite_id": 1, "run_attempt": 1,
                 "pull_requests": [{"number": NUMBER}]},
                {"id": 2, "path": ".github/workflows/cancel.yml", "status": "completed", "conclusion": "skipped",
                 "created_at": "2026-12-15T10:00:00Z", "check_suite_id": 9, "pull_requests": []},
                {"id": 3, "path": ".github/workflows/other.yml", "status": "completed", "conclusion": "failure",
                 "check_suite_id": 5, "pull_requests": [{"number": 99}]},
            ]},
            f"{base}/pulls/{NUMBER}/reviews": [
                {"id": 1, "user": {"login": "dev-one"}, "state": "APPROVED", "commit_id": HEAD},
                {"id": 2, "user": {"login": "dev-two"}, "state": "APPROVED", "commit_id": HEAD},
                {"id": 3, "user": {"login": "app[bot]"}, "state": "APPROVED", "commit_id": HEAD},
                {"id": 4, "user": {"login": "dev-three"}, "state": "APPROVED", "commit_id": HEAD},
            ],
            f"{base}/collaborators/dev-one/permission": {"permission": "write"},
            f"{base}/collaborators/dev-two/permission": {"permission": "read"},
            f"{base}/collaborators/dev-three/permission": GitHubAppError("not_found", 404),
            f"{base}/activity": [{"after": HEAD, "timestamp": "2026-12-15T09:00:00Z"},
                                 {"after": "c" * 40, "timestamp": "2026-12-15T11:00:00Z"}],
            f"{base}/commits/{HEAD}": {"commit": {"committer": {"date": "2026-12-15T08:00:00Z"}}},
            base: {"allow_merge_commit": False, "allow_squash_merge": True, "default_branch": "develop"},
            f"{base}/rules/branches/develop": [],
        },
        files={".github/auto-merge.json": json.dumps({"schema": "auto-merge/v1",
                                                      "classes": {"markdown": {"paths": ["**/*.md"]}}})},
        pulls=[pull()],
    )  # fmt: skip


CONFIG = {
    "auto_merge": {"bases": ["develop"], "protected_paths": ["secret/**"]},
    "a38": {"exclude": ["main"]},
    "lifecycle": {
        "required_workflows": [".github/workflows/check.yml"],
        "ignored_workflows": [".github/workflows/cancel.yml"],
        "required_checks": {".github/workflows/check.yml": ["check"]},
    },
}


@dataclass
class Rules:
    """Stand-ins of the rule modules of the other pieces (their interface only)."""

    config: Any = field(default_factory=lambda: dict(CONFIG))
    policy_loads: bool = True
    gate: bool = True
    gate_lets: bool = False
    gated: list[dict[str, Any]] = field(default_factory=list)
    """The keyword arguments of every `gate_passes` call (empty: an ungated call)."""
    light: bool = True
    named: list[bool] = field(default_factory=list)
    """Whether each `light_passes` call was for a repository that must name a light check."""
    migrations: Any = "success"
    judged: Any = None
    """The changed files the last call of `migrations.state` got."""
    wording: bool = True
    summary_both: bool = True
    bodies: tuple[str | None, str | None] = (None, None)
    ready_hold: Any = field(default_factory=lambda: {"state": "none", "holder": None, "else": "none"})
    reading: dict[str, Any] = field(default_factory=lambda: {"carried_review": False})
    """What the guard's reading says beyond the facts above."""
    guard_named: list[dict[str, Any]] = field(default_factory=list)
    """The keyword arguments of every `guarded` call (empty: a build that names nothing)."""

    def modules(self) -> dict[str, Any]:
        rules = self

        async def trusted(read: Any, repo: str, default_branch: str) -> Any:
            if isinstance(rules.config, Exception):
                raise rules.config
            return rules.config

        def load() -> Any:
            if not rules.policy_loads:
                raise ValueError("does not load")
            return SimpleNamespace(release_rule_bases=lambda: frozenset({"staging"}))

        async def guard_of(read: Any, repo: str, head: str, base_ref: str, *, proven: set[str]) -> tuple[str, str]:
            return "success", "approval"

        async def state(read: Any, repo: str, base_ref: str, statuses: Any, files: Any, *, proven: Any) -> str:
            rules.judged = files
            if isinstance(rules.migrations, Exception):
                raise rules.migrations
            return str(rules.migrations)

        async def files(read: Any, repo: str, base_ref: str, paths: Any) -> bool:
            return paths is None

        async def gate_passes(*_: Any, **named: Any) -> bool:
            rules.gated.append(named)
            if named:
                # a gated repository: the gate holds the head unless the stand-in lets it merge (`gate_lets`)
                return rules.gate_lets
            return rules.gate

        async def light_passes(*_: Any, named: bool, proven: set[str]) -> bool:
            rules.named.append(named)
            return rules.light

        async def guarded(*_: Any, **named: Any) -> Any:
            rules.guard_named.append(named)
            return SimpleNamespace(
                draft_hold="none",
                review1="clean",
                review2="clean",
                bodies=rules.bodies,
                ready_hold=rules.ready_hold,
                **rules.reading,
            )

        async def wording(*_: Any) -> tuple[bool, bool]:
            return rules.wording, rules.summary_both

        return {
            "guard_config": SimpleNamespace(trusted=trusted),
            "policy": SimpleNamespace(load=load, guard_of=guard_of,
                                      own_verdicts=lambda base: frozenset({"agent/approval"})),
            "migrations": SimpleNamespace(state=state, files=files),
            "gate": SimpleNamespace(gate_passes=gate_passes, light_passes=light_passes),
            "guard": SimpleNamespace(guarded=guarded),
            "text": SimpleNamespace(wording=wording),
        }  # fmt: skip


@pytest.fixture
def rules(monkeypatch: pytest.MonkeyPatch) -> Rules:
    found = Rules()
    monkeypatch.setattr(hubfacts, "_rules", found.modules)
    return found


def build(read: Answers, protected: tuple[str, ...] = (".github/workflows/**",)) -> hubfacts.Built:
    return asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=protected, now=NOW))


EXPECTED = {
    "open": True,
    "draft": False,
    "fork": False,
    "base_listed": True,
    "base_release": False,
    "base_default": True,
    "base_excluded": False,
    "base_release_rule": False,
    "mergeable": True,
    "guard": "success",
    "checks": "success",
    "migrations": "success",
    "draft_hold": "none",
    "review2": "clean",
    "changes_requested": False,
    "approvals": 1,
    "protected": False,
    "changes_workflows": False,
    "rules_files": "none",
    "head_at": "2026-12-15T09:00:00.000Z",
    "change_class": "none",
    "class_check": None,
    "head_release": False,
    "review1": "clean",
    "guard_source": "approval",
    "migration_files": False,
    "wording": True,
    "merge_methods": ["squash", "rebase"],
    "light_missing": False,
    "red_checks": False,
    "workflow_red": False,
    "heavy_rows_v2": "success",
    "ready_hold": {"state": "none", "holder": None, "else": "none"},
    "review2_model_read": True,
    "check_details": {"not_started": [], "helpers": [], "time_limit": []},
    "after_pulls": [],
    "summary_both": True,
    "text_check": hubfacts.TEXT_VERSION,
}


def test_a_head_without_a_changed_file_is_a_fact_only_once_github_counted(rules: Rules) -> None:
    """ADR-695, addendum of 2026-12-29: GitHub names 0 files as well while it has not computed the merge state."""
    read = world()
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = []
    read.pulls = [pull(changed_files=0)]
    kept = build(read).facts
    assert kept["no_change_yet"] is True
    found = hubfacts.facts_of(hubfacts.Kept(UUID(int=1), NUMBER, HEAD, kept, True, ()), Conditions())
    assert found.no_change_yet is True
    for mergeable, state in ((None, "unknown"), (True, "unknown"), (None, "draft")):
        read.pulls = [pull(changed_files=0, draft=True, mergeable=mergeable, mergeable_state=state)]
        assert "no_change_yet" not in build(read).facts


def test_a_missing_summary_block_is_a_fact_of_its_own(rules: Rules) -> None:
    """ADR-702, amendment of 2026-12-26: a missing German block changes no fact of the merge."""
    rules.summary_both = False
    built = build(world())
    assert built.facts == {**EXPECTED, "summary_both": False}


def test_the_facts_of_a_finished_head(rules: Rules) -> None:
    built = build(world())
    assert (built.head_sha, built.base_ref) == (HEAD, "develop")
    assert built.facts == EXPECTED
    # the head's checks are the reader's rows; only the merge commit's are kept by the build (E-67)
    assert built.checked == hubfacts.Checked(
        True,
        (MERGE, [{"name": "lint", "status": "completed", "conclusion": "success", "suite": None, "id": 11}], []),
    )


@pytest.mark.parametrize("context", ["agent/hub", "agent/light-checks"])
@pytest.mark.parametrize("state", ["pending", "failure", "error"])
def test_the_hub_s_own_explaining_status_is_no_check_of_the_head(rules: Rules, state: str, context: str) -> None:
    """ADR-1661 step 5, ADR-2915: the statuses the hub writes never count against the head they explain."""
    assert hubfacts.HUB_STATUS == prflow_plan.CONTEXT
    read = world()
    own = {"context": context, "state": state}
    for sha in (HEAD, MERGE):
        listed = read.answers[f"/repos/{REPO}/commits/{sha}/status"]
        read.answers[f"/repos/{REPO}/commits/{sha}/status"] = {
            "statuses": [*listed["statuses"], own],
            "total_count": listed["total_count"] + 1,
        }
    assert build(read).facts == EXPECTED
    # GitHub counts the hub's status in its own word, which then says `unstable`
    read.pulls = [pull(mergeable_state="unstable")]
    assert build(read).facts == EXPECTED


@pytest.mark.parametrize("conclusion", [None, "failure", "success"])
@pytest.mark.parametrize("name", ["test", "check", "agent/light-checks"])
def test_a_check_run_that_only_shows_a_run_is_no_check_of_the_head(
    rules: Rules, name: str, conclusion: str | None
) -> None:
    """ADR-3794: it neither holds the head nor stands in for a check, also under the name of a required one."""
    read = world()
    shown = {
        **run_(name, "", ident=77, suite=9, status="in_progress" if conclusion is None else "completed"),
        "conclusion": conclusion,
        "app": {"id": 6080269, "slug": "dfx-agent"},
    }
    for sha in (HEAD, MERGE):
        read.answers[f"/repos/{REPO}/commits/{sha}/check-runs"]["check_runs"].append(shown)
    assert build(read).facts == EXPECTED
    read.pulls = [pull(mergeable_state="unstable")]  # GitHub counts it in its own word
    assert build(read).facts == EXPECTED


@pytest.mark.parametrize("entry", ["pending", "failure", "error", "success", None])
@pytest.mark.parametrize(
    ("change", "other"),
    [
        ({"mergeable_state": "unstable"}, "pending"),
        ({"mergeable_state": "unstable"}, "failure"),
        ({"mergeable_state": "unstable"}, "run"),
        ({"mergeable_state": "blocked"}, None),
        ({"mergeable_state": "behind"}, None),
        ({"mergeable_state": "dirty", "mergeable": False}, None),
        ({"mergeable_state": "unstable", "mergeable": None}, None),
    ],
)
def test_the_entry_of_the_light_checks_excuses_nothing_but_itself(
    rules: Rules, change: dict[str, Any], other: str | None, entry: str | None
) -> None:
    """ADR-2915: another open or red check, or another word of GitHub, keeps the head from being mergeable."""
    read = world()
    statuses = [] if entry is None else [{"context": "agent/light-checks", "state": entry}]
    if other in ("pending", "failure"):
        statuses.append({"context": "external", "state": other})
    if other == "run":
        read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {"check_runs": [run_("check", "failure", ident=21)]}
        read.answers[f"/repos/{REPO}/check-runs/21/annotations"] = []
    read.answers[f"/repos/{REPO}/commits/{HEAD}/status"] = {"statuses": statuses, "total_count": len(statuses)}
    read.pulls = [pull(**change)]
    assert build(read).facts["mergeable"] is False


def test_an_unstable_head_without_a_status_of_the_hub_is_not_mergeable(rules: Rules) -> None:
    read = world()
    read.pulls = [pull(mergeable_state="unstable")]
    assert build(read).facts["mergeable"] is False
    read.answers[f"/repos/{REPO}/commits/{HEAD}/status"] = GitHubAppError("unavailable", 502)
    assert build(read).facts["mergeable"] is False


def test_the_failing_values_of_facts_that_do_not_read(rules: Rules) -> None:
    read = world()
    base = f"/repos/{REPO}"
    read.answers[f"{base}/pulls/{NUMBER}/files"] = GitHubAppError("unavailable", 502)
    read.answers[f"{base}/commits/{MERGE}/check-runs"] = GitHubAppError("unavailable", 502)
    read.answers[f"{base}/pulls/{NUMBER}/reviews"] = GitHubAppError("forbidden", 403)
    read.answers[f"{base}/activity"] = GitHubAppError("unavailable", 502)
    read.answers[base] = GitHubAppError("unavailable", 502)
    read.files[".github/auto-merge.json"] = GitHubAppError("unavailable", 502)
    rules.policy_loads, rules.gate, rules.light, rules.wording = False, False, False, False
    rules.migrations = GitHubAppError("unavailable", 502)
    built = build(read)
    assert built.facts == {
        # without the lists the build does not say whether a required workflow ended red
        **{name: value for name, value in EXPECTED.items() if name != checks.WORKFLOW_RED},
        "base_release_rule": True,
        "checks": "failure",
        "migrations": "success",  # the head's lists read; the migration status of its own module failed...
        "changes_requested": True,
        "changes_unread": True,  # nobody requests changes: the reviews did not read
        "approvals": 0,
        "protected": True,
        "changes_workflows": None,  # the file list did not read: not known whether it changes a workflow file
        "rules_files": None,  # nor what it changes of the rules documents, which holds the merge (ADR-4767)
        "head_at": "2026-12-15T20:00:00.000Z",
        "migration_files": True,
        "wording": False,
        "merge_methods": [],
        "red_checks": True,
        "heavy_rows_v2": "pending",  # nobody knows a verdict without the lists
        "light_unread": True,
        "checks_unread": True,  # nothing that read is red
        "migrations_unread": True,
        "review2_model_read": False,  # the policy did not load: no Review 2 model decided (WP-29b)
    } | {"migrations": "failure"}
    assert built.checked == hubfacts.Checked(False, None)


@pytest.mark.parametrize(
    ("facts", "shown"),
    [
        ({"migrations": "success", "migration_files": True}, "passed"),
        ({"migrations": "failure", "migration_files": True}, "failed"),
        ({"migrations": "failure", "migration_files": False}, "failed"),
        ({"migrations": "pending", "migration_files": False}, "pending"),
        ({"migrations": "missing", "migration_files": True}, "pending"),
        ({"migrations": "missing", "migration_files": False}, None),
        ({"migrations": "success", "migration_files": False}, None),
        ({"migrations": "undeclared", "migration_files": False}, None),
        ({"migrations": "failure", "migration_files": True, "migrations_unread": True}, None),
        ({}, None),
    ],
)
def test_what_a_page_shows_for_the_migrations(facts: dict[str, Any], shown: str | None) -> None:
    assert hubfacts._migrations_shown(facts).get(hubfacts.MIGRATIONS_SHOWN) == shown


def test_the_build_stores_what_a_page_shows_for_the_migrations_and_no_decision_takes_it(rules: Rules) -> None:
    rules.migrations = "failure"
    facts = build(world()).facts
    assert facts == {**EXPECTED, "migrations": "failure", "migrations_shown": "failed"}
    before = {name: value for name, value in facts.items() if name != hubfacts.MIGRATIONS_SHOWN}
    with_it, without = (
        hubfacts.facts_of(hubfacts.Kept(UUID(int=1), NUMBER, HEAD, kept, True, ()), Conditions())
        for kept in (facts, before)
    )
    assert with_it == without


def test_the_facts_name_each_review_that_requests_changes(rules: Rules) -> None:
    """Review 2 of #3371: the coordinator orders each request once, so it must tell two reviewers apart. A review that
    its author replaced, by an approval or a newer request, stands no more; a comment replaces nothing."""
    read = world()
    states = [("one", "CHANGES_REQUESTED"), ("two", "CHANGES_REQUESTED"), ("one", "APPROVED"), ("three", "DISMISSED")]
    states += [("two", "COMMENTED"), ("four", "CHANGES_REQUESTED"), ("four", "CHANGES_REQUESTED")]
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/reviews"] = [
        {"id": ident, "user": {"login": f"dev-{name}"}, "state": state, "commit_id": HEAD}
        for ident, (name, state) in enumerate(states, start=1)
    ]
    facts = build(read).facts
    assert (facts["changes_requested"], facts["changes_by"]) == (True, [2, 7])
    assert "changes_unread" not in facts
    assert not {"changes_by", "changes_unread"} & build(world()).facts.keys()


def test_the_migrations_are_judged_on_the_changed_files(rules: Rules) -> None:
    build(world())
    assert [item["filename"] for item in rules.judged] == ["src/a.py", "b.md"]


def test_the_budget_is_never_a_failing_value(rules: Rules) -> None:
    """A failure of the budget is raised from every read that otherwise gives a failing value (`rules.read`)."""
    base = f"/repos/{REPO}"
    for path in (
        f"{base}/pulls/{NUMBER}/files",
        f"{base}/commits/{HEAD}/check-runs",
        f"{base}/actions/runs",
        f"{base}/pulls/{NUMBER}/reviews",
        f"{base}/collaborators/dev-one/permission",
        f"{base}/activity",
        f"{base}/commits/{HEAD}",
        f"{base}/rules/branches/develop",
    ):
        read = world()
        read.answers[path] = GitHubAppError("rate_limited", 403)
        with pytest.raises(GitHubAppError, match="rate_limited"):
            build(read)
    read = world()
    read.files[".github/auto-merge.json"] = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError, match="throttled"):
        build(read)
    read = world()
    rules.migrations = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError, match="throttled"):
        build(read)


def test_a_pull_request_that_cannot_be_built(rules: Rules) -> None:
    read = world()
    read.pulls = [pull(head={"sha": "short"})]
    with pytest.raises(hubfacts.Unbuilt, match="pull_invalid"):
        build(read)
    read.pulls = [pull(base={"ref": "develop", "repo": {}})]
    read.answers[f"/repos/{REPO}"] = {"default_branch": None}
    with pytest.raises(hubfacts.Unbuilt, match="pull_invalid"):
        build(read)
    read = world()
    rules.config = ValueError("refused by the guard's schema")
    with pytest.raises(hubfacts.Unbuilt, match="config_invalid"):
        build(read)
    rules.config = dict(CONFIG)
    read = world()
    read.pulls = [pull(), pull(head={"sha": "c" * 40})]
    with pytest.raises(hubfacts.Moved):
        build(read)


def test_the_default_branch_of_the_repository_and_a_fork_and_a_release_head(rules: Rules) -> None:
    read = world()
    read.pulls = [pull(base={"ref": "develop", "repo": {}}, head={"sha": HEAD, "ref": "develop", "repo": None})]
    built = build(read)
    assert (built.facts["base_default"], built.facts["fork"], built.facts["head_release"]) == (True, True, False)
    read = world()
    read.pulls = [pull(head={"sha": HEAD, "ref": "Staging", "repo": {"full_name": "o/r"}})]
    assert build(read).facts["head_release"] is True
    read.pulls = [pull(head={"sha": HEAD, "ref": "main", "repo": {"name": "unread"}})]
    assert build(read).facts["head_release"] is True  # the head's repository does not read: counts as a release
    read.pulls = [pull(head={"sha": HEAD, "ref": None, "repo": {"full_name": "o/r"}})]
    assert build(read).facts["head_release"] is True


FORK_CONFIG = {
    **CONFIG,
    "a38": {"enforce": ["develop"], "exclude": ["main"], "default": "exclude"},
    "public_ci_on_github": True,
    "one_review_authors": ["dev-one"],
    "workflow_approval": {"enabled": True, "workflows": [".github/workflows/check.yml"]},
    "lifecycle": {**CONFIG["lifecycle"], "enabled": True},  # type: ignore[dict-item]
}
"""A trusted file under which the held runs of a fork's head may be approved (ADR-1661 step 5)."""


def _fork(**change: Any) -> dict[str, Any]:
    found = pull(head={"sha": HEAD, "ref": "feature", "repo": {"full_name": "fork/r"}}, user={"login": "Dev-One"})
    found["base"] = {"ref": "develop", "repo": {"default_branch": "develop", "private": False}}
    found.update(change)
    return found


def test_a_fork_s_head_gets_the_facts_of_the_approval_of_its_held_runs(rules: Rules) -> None:
    """`fork_approval` (ADR-1661 step 5): only for a fork's head, every flag from the trusted file, the opener, the
    repository's visibility and the changed paths; auto-merge's own facts stay as they are."""
    assert hubfacts.FORK_APPROVAL not in build(world()).facts  # a head of the repository itself
    rules.config = dict(FORK_CONFIG)
    read = world()
    read.pulls = [_fork()]
    built = build(read)
    assert built.facts[hubfacts.FORK_APPROVAL] == {
        "workflow_approval": True,
        "one_review_author": True,
        "public_ci": True,
        "ci_unchanged": True,
        "enforced": True,
        "reviews_on_head": True,
    }
    assert {name: value for name, value in built.facts.items() if name != hubfacts.FORK_APPROVAL} == {
        **EXPECTED,
        "fork": True,
        "head_release": False,
    }


@pytest.mark.parametrize(
    ("config", "change", "files", "flags"),
    [
        # no trusted file: the guard enforces every base, and nothing else is enabled
        (None, {}, None, {"workflow_approval": False, "one_review_author": False, "public_ci": False}),
        # the guard's scope decides the base, not only `a38.exclude`
        ({"a38": {"enforce": [], "exclude": [], "default": "exclude"}}, {}, None, {"enforced": False}),
        ({"a38": {"enforce": [], "exclude": [], "default": "enforce"}}, {}, None, {}),
        ({"a38": {"enforce": [], "exclude": ["develop"], "default": "enforce"}}, {}, None, {"enforced": False}),
        ({"a38": {"exclude": ["main"]}}, {}, None, {"enforced": False}),  # a scope out of form decides nothing
        ({"workflow_approval": {"enabled": False, "workflows": []}}, {}, None, {"workflow_approval": False}),
        ({"public_ci_on_github": False}, {}, None, {"public_ci": False}),
        ({"lifecycle": {"enabled": False, "required_workflows": [".github/workflows/check.yml"]}}, {}, None,
         {"public_ci": False}),
        ({}, {"base": {"ref": "develop", "repo": {"default_branch": "develop", "private": True}}}, None,
         {"public_ci": False}),
        ({}, {"base": {"ref": "develop", "repo": {"default_branch": "develop"}}}, None, {"public_ci": False}),
        ({}, {"user": {"login": "someone-else"}}, None, {"one_review_author": False}),
        ({}, {"user": None}, None, {"one_review_author": False}),
        ({}, {}, [{"filename": "src/a.py"}, {"filename": ".github/workflows/check.yml"}], {"ci_unchanged": False}),
        ({}, {}, [{"filename": ".github/actions/x/action.yml", "previous_filename": "src/x"}], {"ci_unchanged": False}),
        ({}, {}, [{"filename": "src/b.py", "previous_filename": ".github/workflows/old.yml"}], {"ci_unchanged": False}),
        # the guard's own configuration: changed, renamed to it or renamed from it (Review 2)
        ({}, {}, [{"filename": ".github/pr-guard.json"}], {"ci_unchanged": False}),
        ({}, {}, [{"filename": ".github/pr-guard.json", "previous_filename": "x.json"}], {"ci_unchanged": False}),
        ({}, {}, [{"filename": "x.json", "previous_filename": ".github/pr-guard.json"}], {"ci_unchanged": False}),
        ({}, {}, [{"filename": ".github/auto-merge.json"}, {"filename": "docs/.github/pr-guard.json"}], {}),
        ({}, {}, GitHubAppError("unavailable", 502), {"ci_unchanged": False}),
    ],
)  # fmt: skip
def test_each_flag_of_the_fork_approval_fails_closed(
    rules: Rules, config: dict[str, Any] | None, change: dict[str, Any], files: Any, flags: dict[str, bool]
) -> None:
    """`config` None: the repository has no trusted file; else what it changes of `FORK_CONFIG`."""
    rules.config = {} if config is None else {**FORK_CONFIG, **config}
    read = world()
    read.pulls = [_fork(**change)]
    if files is not None:
        read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = files
        read.pulls = [_fork(changed_files=1, **change)]
    expected = {
        "workflow_approval": True,
        "one_review_author": True,
        "public_ci": True,
        "ci_unchanged": True,
        "enforced": True,
        "reviews_on_head": True,
    }
    assert build(read).facts[hubfacts.FORK_APPROVAL] == {**expected, **flags}


@pytest.mark.parametrize("reading", [{"carried_review": True}, {}])
def test_a_review_an_earlier_head_was_given_allows_no_approval_of_a_fork(rules: Rules, reading: dict[str, Any]) -> None:
    """A counted review comment the visual baseline carry keeps, or a reading that does not say whether one is."""
    rules.config, rules.reading = dict(FORK_CONFIG), reading
    read = world()
    read.pulls = [_fork()]
    assert build(read).facts[hubfacts.FORK_APPROVAL]["reviews_on_head"] is False


@pytest.mark.parametrize(
    ("change", "facts"),
    [
        # no lifecycle at all: nothing required, no workflow read
        ({"config": {}}, {"checks": "success", "light_missing": False}),
        # a required workflow without any run on the head or the merge commit
        ({"lifecycle": {"required_workflows": [".github/workflows/none.yml"]}}, {"checks": "pending",
                                                                                "light_missing": True}),
        # workflow runs that do not read: the requirement and the ignored suites fail closed
        ({"runs": GitHubAppError("unavailable", 502)}, {"checks": "failure"}),
        # only ignored workflows: a run that does not read fails closed as well
        ({"lifecycle": {"required_workflows": [], "ignored_workflows": ["x"]},
          "runs": GitHubAppError("unavailable", 502)}, {"checks": "failure"}),
    ],
)  # fmt: skip
def test_the_lifecycle_decides_the_checks(rules: Rules, change: dict[str, Any], facts: dict[str, Any]) -> None:
    read = world()
    if "config" in change:
        rules.config = change["config"]
    if "lifecycle" in change:
        rules.config = {**CONFIG, "lifecycle": change["lifecycle"]}
    if "runs" in change:
        read.answers[f"/repos/{REPO}/actions/runs"] = change["runs"]
    found = build(read).facts
    assert {name: found[name] for name in facts} == facts
    # unread workflow runs leave `light_missing` false: only this fact tells it from light checks that ran
    required = change.get("lifecycle", CONFIG["lifecycle"]).get("required_workflows")
    assert found.get(hubfacts.LIGHT_UNREAD, False) is ("runs" in change and bool(required))
    # they hold the head, also where they are only ignored, and are no failure of it
    assert found.get(checks.UNREAD, False) is ("runs" in change)
    assert found[checks.WORKFLOW_RED] is False


@pytest.mark.parametrize(
    ("lifecycle", "running", "named"),
    [
        (CONFIG["lifecycle"], False, None),
        ({"required_workflows": [".github/workflows/none.yml"], "required_checks": {
            ".github/workflows/none.yml": ["unit", "check"]}}, False,
         {"missing": [".github/workflows/none.yml", "unit"], "running": [], "read": True,
          "ran": [".github/workflows/check.yml"]}),
        (CONFIG["lifecycle"], True, {"missing": [], "running": [".github/workflows/check.yml"], "read": True,
                                     "ran": [".github/workflows/check.yml"]}),
        (CONFIG["lifecycle"], None, {"missing": [], "running": [], "read": False}),
        ({"required_workflows": [".github/workflows/none.yml", ".github/workflows/check.yml"]}, "skipped",
         {"missing": [".github/workflows/check.yml", ".github/workflows/none.yml"], "running": [], "read": True}),
        (CONFIG["lifecycle"], "skipped", {"missing": [".github/workflows/check.yml"], "running": [], "read": True}),
        # GitHub could not start it: no job ran, so the hub starts it (red before: it stood under `ran`)
        (CONFIG["lifecycle"], "startup_failure",
         {"missing": [".github/workflows/check.yml"], "running": [], "read": True}),
    ],
    ids=["nothing open", "a workflow and a check without a run", "a running workflow", "workflow runs unread",
         "a skipped workflow beside a missing one", "a skipped workflow alone", "a workflow that could not start"],
)  # fmt: skip
def test_what_the_lifecycle_waits_for_is_kept_by_name(
    rules: Rules, lifecycle: dict[str, Any], running: bool | str | None, named: dict[str, Any] | None
) -> None:
    """For the release page (ADR-1821 section 12): the words `pending` and `failure` name nothing a person could
    except. Red without the change: no such fact; auto-merge's own facts and key are the same with and without it."""
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    read, path = world(), f"/repos/{REPO}/actions/runs"
    if running is None:
        read.answers[path] = GitHubAppError("unavailable", 502)
    elif isinstance(running, str):
        read.answers[path]["workflow_runs"][0].update(conclusion=running)
    elif running:
        read.answers[path]["workflow_runs"][0].update(status="in_progress", conclusion=None)
    built = build(read)
    assert built.facts.get(checks.LIFECYCLE_OPEN) == named
    assert (checks.LIFECYCLE_OPEN in built.facts) is (named is not None)
    # a workflow GitHub only skipped has no result, so the start of the light checks belongs to the head
    # (Review 1 of #3852; red before: "a skipped workflow alone" was not missing and never started)
    lacks = named is not None and any(name.startswith(".github/workflows/") for name in named["missing"])
    assert built.facts["light_missing"] is lacks


ANSWERS = [(True, "clean"), (True, "unstable"), (True, "blocked"), (False, "dirty"), (None, "unknown")]


@pytest.mark.parametrize(("mergeable", "word"), ANSWERS)
def test_githubs_two_answers_on_the_merge_are_kept_for_the_release_alone(
    rules: Rules, monkeypatch: pytest.MonkeyPatch, mergeable: bool | None, word: str
) -> None:
    """For the release page (ADR-1821 section 12): whether GitHub sees a conflict and its word are two facts. Red
    without the change: `blocked` and an answer not computed yet looked like a conflict. The `mergeable` of auto-merge
    stays true for `clean` alone, for the release and for every other pull request, repository and base, which keep no
    such fact and whose facts are the ones of before - but for the mark of a merge state GitHub has not computed yet
    (ADR-3487)."""
    answer = {"mergeable": mergeable, "mergeable_state": word}
    unread = {hubfacts.MERGEABLE_UNREAD: True} if word == "unknown" else {}
    read = world()
    read.pulls = [pull(**answer)]
    assert build(read).facts == {**EXPECTED, "mergeable": word == "clean", **unread}
    monkeypatch.setitem(globals(), "REPO", "dfxswiss/agent")
    for head, base, kept in (("staging", "main", True), ("feature", "main", False), ("staging", "develop", False)):
        read = world()
        read.answers[f"/repos/{REPO}/rules/branches/main"] = []
        found = {"sha": HEAD, "ref": head, "repo": {"full_name": "DFXswiss/agent"}}
        read.pulls = [pull(**answer, head=found, base={"ref": base, "repo": {"default_branch": "develop"}})]
        facts = build(read).facts
        assert facts["mergeable"] is (word == "clean")
        assert facts.get(hubfacts.GITHUB_MERGE) == ({"mergeable": mergeable, "state": word} if kept else None)


@pytest.mark.parametrize(
    ("login", "origin", "counted"),
    [
        ("dfx-agent[bot]", ("staging", "main", "DFXswiss/agent"), 1),
        ("dfx-agent[bot]", ("staging", "main", "somebody/agent"), 0),
        ("app[bot]", ("staging", "main", "DFXswiss/agent"), 0),
        ("dfx-agent[bot]", ("feature", "main", "DFXswiss/agent"), 0),
        ("dfx-agent[bot]", ("staging", "develop", "DFXswiss/agent"), 0),
        ("dfx-agent[bot]", ("develop", "staging", "DFXswiss/agent"), 0),
    ],
)
def test_the_platforms_app_approves_a_release_and_nothing_else(
    rules: Rules, monkeypatch: pytest.MonkeyPatch, login: str, origin: tuple[str, str, str], counted: int
) -> None:
    """ADR-1821 section 7: the App writes the review a person's passkey approval ordered. Red on the old state: no
    approval of an App counted, so the merge never saw it."""
    head, base, source = origin
    monkeypatch.setitem(globals(), "REPO", "dfxswiss/agent")
    read = world()
    read.answers[f"/repos/{REPO}/rules/branches/{base}"] = []
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/reviews"] = [
        {"id": 1, "user": {"login": login}, "state": "APPROVED", "commit_id": HEAD}
    ]
    found = {"sha": HEAD, "ref": head, "repo": {"full_name": source}}
    read.pulls = [pull(head=found, base={"ref": base, "repo": {"default_branch": "develop"}})]
    assert build(read).facts["approvals"] == counted


@pytest.mark.parametrize("other", ["success", "failure"])
def test_the_checks_of_an_ignored_workflow_are_kept_for_the_release_alone(
    rules: Rules, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """For the release page (ADR-1821 section 12): the merge leaves out the runs of a workflow the lifecycle ignores
    (`checks` stays `success`), while `red_checks` counts them; the page needs their IDs to leave out the same ones."""
    monkeypatch.setitem(globals(), "REPO", "dfxswiss/agent")
    for head, base in (("staging", "main"), ("feature", "main")):
        read = world()
        read.answers[f"/repos/{REPO}/rules/branches/main"] = []
        runs = [run_("check", ident=20), run_("cancel", "failure", suite=9, ident=21), run_("more", other, ident=22)]
        read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {"check_runs": runs}
        read.answers.update({f"/repos/{REPO}/check-runs/{n}/annotations": [] for n in (21, 22)})
        found = {"sha": HEAD, "ref": head, "repo": {"full_name": "DFXswiss/agent"}}
        read.pulls = [pull(head=found, base={"ref": base, "repo": {"default_branch": "develop"}})]
        facts = build(read).facts
        # no constant holds the hub's own repository to a verdict on its rows: here no setting asks for it (ADR-3478)
        assert (facts["checks"], facts["red_checks"], facts[checks.ROWS]) == (other, True, "success")
        kept = {"runs": [21], "suites": [9], "red_checks": other == "failure"}
        assert facts.get(checks.IGNORED) == (kept if head == "staging" else None)


@pytest.mark.parametrize(
    ("path", "conclusion", "expected"),
    [("cancel.yml", "skipped", "success"), ("more.yml", "skipped", "failure"), ("more.yml", "failure", "failure")],
    ids=["ignored", "not ignored, skipped", "not ignored, failed"],
)
def test_an_ignored_run_linked_only_to_a_stacked_pull_request_holds_no_head(
    rules: Rules, path: str, conclusion: str, expected: str
) -> None:
    """ADR-695, addendum of 2026-12-15 as changed on 2026-12-29: a pull request stacked on this branch gets a
    canceller's run of its own at this head. Red without the change: its skipped check run made `checks` a `failure`.
    Any other workflow still counts: the base has its file (addendum of 2026-12-31)."""
    read, tip = world(), "d" * 40
    listed = [{"name": name, "path": f".github/workflows/{name}"} for name in ("check.yml", "more.yml")]
    read.answers[f"/repos/{REPO}/git/ref/heads/develop"] = {"object": {"sha": tip}}
    read.answers[f"/repos/{REPO}/contents/.github/workflows"] = listed
    read.answers[f"/repos/{REPO}/actions/runs"]["workflow_runs"].append(
        {"id": 4, "path": f".github/workflows/{path}", "status": "completed", "conclusion": conclusion,
         "created_at": "2026-12-15T10:00:00Z", "check_suite_id": 12, "pull_requests": [{"number": 99}]}
    )  # fmt: skip
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [
            run_("check", ident=20),
            run_("cancel older test run", "skipped", suite=9, ident=21),
            run_("cancel older test run", conclusion, suite=12, ident=22),
        ]
    }
    read.answers.update({f"/repos/{REPO}/check-runs/{n}/annotations": [] for n in (21, 22)})
    assert build(read).facts["checks"] == expected


def test_a_run_linked_only_to_another_pull_request_is_no_run_of_a_required_workflow(rules: Rules) -> None:
    """ADR-695, addendum of 2026-12-15 as changed on 2026-12-29: only the ignored workflows look at such runs; a
    required workflow with no other run has not run for this pull request."""
    read = world()
    read.answers[f"/repos/{REPO}/actions/runs"]["workflow_runs"][0].update(pull_requests=[{"number": 99}])
    facts = build(read).facts
    assert facts["light_missing"] is True
    assert facts["checks"] != "success"


def _workflow(path: str, status: str, suite: int) -> dict[str, Any]:
    return {"id": suite, "path": f".github/workflows/{path}", "status": status, "conclusion": None,
            "created_at": "2026-12-15T10:00:00Z", "check_suite_id": suite, "pull_requests": []}  # fmt: skip


@pytest.mark.parametrize(
    ("workflows", "runs", "expected"),
    [
        # the workflow never ran; another required one names no check and stands under its file name
        ([], [], [["check", False], ["plain.yml", False]]),
        # its run is going and has not reached the check
        ([_workflow("check.yml", "queued", 1), _workflow("plain.yml", "queued", 2)], [], [["check", True]]),
        # the check runs, a job of a called workflow counts as it
        ([_workflow("check.yml", "in_progress", 1), _workflow("plain.yml", "completed", 2)],
         [run_("check / unit", status="in_progress")], []),
    ],
    ids=["never", "waits", "ran"],
)  # fmt: skip
def test_the_details_name_the_required_checks_without_a_run(
    rules: Rules, workflows: list[Any], runs: list[Any], expected: list[Any]
) -> None:
    lifecycle = {
        "required_workflows": [".github/workflows/check.yml", ".github/workflows/plain.yml"],
        "ignored_workflows": [],
        "required_checks": {".github/workflows/check.yml": ["check"]},
    }
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    read = world()
    read.answers[f"/repos/{REPO}/actions/runs"] = {"workflow_runs": workflows}
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {"check_runs": runs}
    assert build(read).facts["check_details"]["not_started"] == expected


def test_the_details_name_the_helper_jobs_and_the_runs_the_time_limit_stopped(rules: Rules) -> None:
    read = world()
    canceller = "cancel older runs (check) / nothing to run"
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [
            run_("check", "cancelled", ident=21),
            run_("unit", "cancelled", ident=22),
            run_("types", "failure", ident=23),
            run_(canceller, "skipped", suite=9, ident=24),
            run_("lint", "skipped", suite=9, ident=25),  # the merge commit has a check of this name
            run_("${{ matrix.name }}", "skipped", ident=26),
        ]
    }
    limit = "The job has exceeded the maximum execution time of 3m0s"
    for ident, message in ((21, limit), (22, "The run was canceled by @someone."), (24, limit)):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    read.answers[f"/repos/{REPO}/check-runs/23/annotations"] = GitHubAppError("unavailable", 502)
    assert build(read).facts["check_details"] == {
        "not_started": [],
        "helpers": ["${{ matrix.name }}", canceller],
        "time_limit": [21],
        "first_loss": True,
    }


def test_the_details_name_the_runs_a_runner_or_github_ended(rules: Rules) -> None:
    read = world()
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("check", "failure", ident=21), run_("unit", "failure", ident=22)]
    }
    lost, failed = "The runner has received a shutdown signal.", "Process completed with exit code 1."
    for ident, message in ((21, lost), (22, failed)):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    assert (details["time_limit"], details["runner"]) == ([], [21])


def _ended(path: str, conclusion: str | None, suite: int, hour: int = 10, status: str = "completed") -> dict[str, Any]:
    run = {"path": f".github/workflows/{path}", "status": status, "conclusion": conclusion, "check_suite_id": suite}
    return {**run, "id": suite, "created_at": f"2026-12-15T{hour}:00:00Z", "pull_requests": [{"number": NUMBER}]}


def _undated(path: str, conclusion: str | None, suite: int, status: str = "completed") -> dict[str, Any]:
    """A run without a time: it may be the newest one, whatever the others say (`checks.latest`)."""
    return {**_ended(path, conclusion, suite, status=status), "created_at": None}


@pytest.mark.parametrize("message", ["The job has exceeded the maximum execution time of 3m0s",
                                     "The runner has received a shutdown signal."])  # fmt: skip
def test_the_details_name_the_workflows_that_passed_beside_a_run_nothing_in_the_change_ended(
    rules: Rules, message: str
) -> None:
    """Red before: the facts named none, so the second start of the light checks repeated a workflow that had passed.
    Named is one whose newest run that was not skipped succeeded, and none of whose check runs is the ended one."""
    read = world()
    read.answers[f"/repos/{REPO}/actions/runs"] = {
        "workflow_runs": [
            _ended("limited.yml", "cancelled", 1),
            _ended("green.yml", "failure", 2),
            _ended("green.yml", "success", 3, hour=11),
            _ended("green.yml", "skipped", 4, hour=12),
            _ended("red.yml", "success", 5),
            _ended("red.yml", "failure", 6, hour=11),
            _ended("again.yml", "success", 7),
            _ended("again.yml", None, 8, hour=11, status="in_progress"),
            _ended("lenient.yml", "success", 9),  # it succeeded although a job of it was ended
            _ended("unsure.yml", "success", 10),
            {**_ended("unsure.yml", "failure", 11), "created_at": None},  # it may be the newest one
        ]
    }
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("unit", "cancelled", suite=1, ident=21), run_("extra", "cancelled", suite=9, ident=22)]
    }
    for ident in (21, 22):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    assert details["passed"] == [".github/workflows/green.yml"]
    assert (details["running"], details["first_loss"]) == ([".github/workflows/again.yml"], True)
    # without such a run no start follows that needs the names, so the facts stay as they were
    for ident in (21, 22):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = []
    assert not {"passed", "running", "first_loss"} & set(build(read).facts["check_details"])


@pytest.mark.parametrize(
    ("runs", "running", "first"),
    [
        ([_ended("a.yml", "cancelled", 1), _ended("b.yml", None, 2, status="in_progress")], ["b.yml"], True),
        ([_ended("a.yml", "cancelled", 1), _ended("b.yml", None, 2, status="queued")], ["b.yml"], True),
        # its job is lost already, so it cannot pass: started again at once, not waited for
        ([_ended("a.yml", None, 1, status="in_progress"), _ended("b.yml", "success", 2)], None, True),
        ([_ended("a.yml", "skipped", 3, hour=9), _ended("a.yml", "cancelled", 1)], None, True),
        # it was started once more, and that run was lost as well
        ([_ended("a.yml", "cancelled", 3, hour=9), _ended("a.yml", "cancelled", 1)], None, None),
        ([_ended("a.yml", "cancelled", 1), _ended("b.yml", "cancelled", 2)], None, True),
        # red before: no time tells which run is the newest, and the stopped one hid the other, which a start repeated
        ([_ended("a.yml", "cancelled", 1), _undated("a.yml", None, 2, "in_progress")], ["a.yml"], None),
        ([_undated("a.yml", "cancelled", 1), _ended("a.yml", None, 2, status="queued")], ["a.yml"], None),
        # the one that still runs is the one that lost a job, or nothing runs any more
        ([_undated("a.yml", None, 1, "in_progress"), _ended("a.yml", "success", 2)], None, None),
        ([_ended("a.yml", "cancelled", 1), _undated("a.yml", "success", 2)], None, None),
    ],
)
def test_the_details_name_what_still_runs_and_whether_a_lost_workflow_was_started_again(
    rules: Rules, runs: list[dict[str, Any]], running: list[str] | None, first: bool | None
) -> None:
    read = world()
    read.answers[f"/repos/{REPO}/actions/runs"] = {"workflow_runs": runs}
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("unit", "cancelled", suite=1, ident=21)]
    }
    message = "The runner has received a shutdown signal."
    read.answers[f"/repos/{REPO}/check-runs/21/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    expected = None if running is None else [f".github/workflows/{name}" for name in running]
    assert (details.get("running"), details.get("first_loss")) == (expected, first)


@pytest.mark.parametrize(
    ("known", "first"), [([], None), ([21], True)], ids=["only the one without a suite", "beside one with a suite"]
)
def test_a_stopped_check_without_a_suite_stops_no_running_workflow_without_one(
    rules: Rules, known: list[int], first: bool | None
) -> None:
    """Red before: both missing IDs counted as the same suite, so the workflow that still ran was no longer named and a
    start repeated it. Only a known suite ties a stopped check to its workflow."""
    read = world()
    running = {**_ended("b.yml", None, 2, status="in_progress"), "check_suite_id": None}
    read.answers[f"/repos/{REPO}/actions/runs"] = {"workflow_runs": [_ended("a.yml", "cancelled", 1), running]}
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [
            run_("extra", "cancelled", suite=None, ident=22),
            *(run_("unit", "cancelled", suite=1, ident=ident) for ident in known),
        ]
    }
    message = "The runner has received a shutdown signal."
    for ident in (*known, 22):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    assert sorted(details["runner"]) == [*known, 22]
    assert (details.get("running"), details.get("first_loss")) == ([".github/workflows/b.yml"], first)


@pytest.mark.parametrize("runs", [1, 2])
def test_a_workflow_whose_second_run_was_lost_without_a_suite_is_named_as_retried(rules: Rules, runs: int) -> None:
    """Red before: nothing tied the stopped check to the second run of `a.yml`, so beside the first loss of `b.yml` the
    facts said only that no lost workflow was started once more, and the further start gave `a.yml` a third run."""
    read = world()
    again = {**_ended("a.yml", "cancelled", 3, hour=11), "check_suite_id": None}
    read.answers[f"/repos/{REPO}/actions/runs"] = {
        "workflow_runs": [*[_ended("a.yml", "cancelled", 1)][: runs - 1], again, _ended("b.yml", "cancelled", 2)]
    }
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("unit", "cancelled", suite=None, ident=21), run_("extra", "cancelled", suite=2, ident=22)]
    }
    message = "The runner has received a shutdown signal."
    for ident in (21, 22):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    assert sorted(details["runner"]) == [21, 22]
    assert details["first_loss"] is True
    assert details.get("retried") == ([".github/workflows/a.yml"] if runs == 2 else None)


@pytest.mark.parametrize(
    ("runs", "suite", "first", "retried"),
    [
        # GitHub could not start the second run: nothing ran, so the further start takes the workflow in
        ([_ended("a.yml", "cancelled", 1), _ended("a.yml", "startup_failure", 3, hour=11),
          _ended("b.yml", "cancelled", 2)], 1, True, None),
        ([_ended("a.yml", "cancelled", 1), _ended("a.yml", "startup_failure", 3, hour=11)], 1, True, None),
        # the second attempt of one run is a second run, also where no suite ties its lost check to it
        ([{**_ended("a.yml", "cancelled", 1), "run_attempt": 2}], 1, None, None),
        ([{**_ended("a.yml", "cancelled", 1), "run_attempt": 2, "check_suite_id": None},
          _ended("b.yml", "cancelled", 2)], None, True, [".github/workflows/a.yml"]),
        # only its third attempt had no job
        ([{**_ended("a.yml", "startup_failure", 1), "run_attempt": 3}], 1, None, None),
        # it ran twice under one ID, and its third attempt was skipped: both earlier ones count
        ([{**_ended("a.yml", "skipped", 1), "run_attempt": 3}, _ended("b.yml", "cancelled", 2)],
         None, True, [".github/workflows/a.yml"]),
        ([{**_ended("a.yml", "skipped", 1), "run_attempt": 3}, _ended("b.yml", "cancelled", 2)], 1, None, None),
        ([_ended("a.yml", "cancelled", 1), {**_ended("a.yml", "skipped", 3, hour=11), "run_attempt": 2}],
         1, None, None),
        # it ran once, and nothing started it once more
        ([{**_ended("a.yml", "skipped", 1), "run_attempt": 2}], 1, True, None),
        # a skipped run decides nothing beside one that passed
        ([_ended("a.yml", "success", 1), {**_ended("a.yml", "skipped", 3, hour=11), "run_attempt": 2},
          _ended("b.yml", "cancelled", 2)], None, True, None),
    ],
    ids=["beside another first loss", "alone", "an attempt", "an attempt without a suite", "a third attempt",
         "a skipped third attempt", "a skipped third attempt with a suite", "a skipped attempt of a second run",
         "a skipped second attempt", "a skipped attempt after a pass"],
)  # fmt: skip
def test_a_second_run_is_an_attempt_or_a_run_that_had_a_job(
    rules: Rules, runs: list[dict[str, Any]], suite: int | None, first: bool | None, retried: list[str] | None
) -> None:
    """Red before: a run without a job counted as the second run, and the second attempt of a run did not; and a run
    whose last attempt was skipped lost its earlier attempts, so the further start gave its workflow a third one."""
    read = world()
    read.answers[f"/repos/{REPO}/actions/runs"] = {"workflow_runs": runs}
    read.answers[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("unit", "cancelled", suite=suite, ident=21), run_("extra", "cancelled", suite=2, ident=22)]
    }
    message = "The runner has received a shutdown signal."
    for ident in (21, 22):
        read.answers[f"/repos/{REPO}/check-runs/{ident}/annotations"] = [{"title": "", "message": message}]
    details = build(read).facts["check_details"]
    assert (details.get("first_loss"), details.get("retried")) == (first, retried)


def test_the_details_of_the_checks_are_no_part_of_what_auto_merge_decides(rules: Rules) -> None:
    facts = build(world()).facts
    kept = hubfacts.Kept(UUID(int=1), NUMBER, HEAD, facts, True)
    changed = replace(kept, facts={**facts, "check_details": {"not_started": [["x", False]]}})
    assert hubfacts.facts_of(kept, Conditions()) == hubfacts.facts_of(changed, Conditions())


@pytest.mark.parametrize(
    ("answers", "readable"),
    [
        ({"check-runs": {"check_runs": ["not a run"]}}, False),
        ({"check-runs": {"check_runs": [run_("check", status="Done")]}}, False),
        ({"status": {"statuses": "x"}}, False),
        ({"status": {"statuses": ["x"]}}, False),
        ({"status": {"statuses": [], "total_count": 3}}, False),
        ({"check-runs": {"check_runs": [{"name": "", "status": "completed", "conclusion": "success"}]}}, True),
    ],
)
def test_lists_out_of_form_or_cut_do_not_read(rules: Rules, answers: dict[str, Any], readable: bool) -> None:
    read = world()
    for name, value in answers.items():
        read.answers[f"/repos/{REPO}/commits/{HEAD}/{name}"] = value
    built = build(read)
    assert built.checked.read is readable


def test_an_empty_name_is_githubs_default_and_a_long_one_is_cut_to_the_row(rules: Rules) -> None:
    read = world()
    long = "é" * hubfacts.NAME_LENGTH
    read.answers[f"/repos/{REPO}/commits/{MERGE}/check-runs"] = {
        "check_runs": [{"id": 3, "name": "", "status": "completed", "conclusion": "success"}, run_(long, ident=0)]
    }
    read.answers[f"/repos/{REPO}/commits/{MERGE}/status"] = {
        "statuses": [{"id": 4, "context": "", "state": "success"}],
        "total_count": 1,
    }
    merged = build(read).checked.merge
    assert merged is not None
    sha, runs, statuses = merged
    assert (sha, runs[0]["name"], runs[0]["id"], statuses[0]["context"]) == (MERGE, "check", 3, "default")
    assert len(runs[1]["name"].encode()) <= hubfacts.NAME_LENGTH
    assert runs[1]["id"] is None


def test_a_head_without_merge_commit_and_a_cut_file_list(rules: Rules) -> None:
    read = world()
    read.pulls = [pull(merge_commit_sha=None, changed_files=5)]
    built = build(read)
    assert built.checked == hubfacts.Checked(True, None)  # the head is its own: nothing to keep beside the reader's
    assert built.facts["protected"] is True  # fewer files than GitHub counts: the list may be cut
    assert built.facts[hubfacts.WORKFLOWS] is None  # and so it is not known whether it changes a workflow file


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([{"filename": "src/a.py"}, {"filename": ".github/pr-guard.json"}], False),  # below .github/, no workflow
        ([{"filename": ".github/workflows/ci.yml", "status": "modified"}], True),
        ([{"filename": ".github/workflows/old.yml", "status": "removed"}], True),  # a deletion
        # a rename out of the directory and one into it: the old path counts as much as the new one
        ([{"filename": "ci/old.yml", "previous_filename": ".github/workflows/old.yml", "status": "renamed"}], True),
        ([{"filename": ".github/workflows/new.yml", "previous_filename": "ci/new.yml", "status": "renamed"}], True),
        ([{"filename": ".github/workflows-notes.md"}], False),  # only the directory itself
    ],
)
def test_the_fact_whether_the_head_changes_a_workflow_file(
    rules: Rules, files: list[dict[str, str]], expected: bool
) -> None:
    """ADR-1759 section 3: the merge writer asks for the permission `workflows` exactly when the head changes a file
    below `.github/workflows/`; the fact comes from the file list the build reads anyway."""
    read = world()
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = files
    read.pulls = [pull(changed_files=len(files))]
    assert build(read).facts[hubfacts.WORKFLOWS] is expected


def test_an_unknown_file_list_is_not_known_to_change_workflows() -> None:
    assert hubfacts.changes_workflows(None) is None
    assert hubfacts.changes_workflows([]) is False
    assert hubfacts.changes_workflows(["docs/a.md", ".github/workflows/a.yml"]) is True


def test_a_protected_path_and_a_class(rules: Rules) -> None:
    read = world()
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = [{"filename": "secret/a"}]
    read.pulls = [pull(changed_files=1)]
    assert build(read).facts["protected"] is True
    read = world()
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = [{"filename": "a.md"}]
    read.pulls = [pull(changed_files=1)]
    assert build(read).facts["change_class"] == "markdown"
    for broken in (None, "{"):
        read.files[".github/auto-merge.json"] = broken
        assert build(read).facts["change_class"] == "none"


TESTS_CLASS = json.dumps({"schema": "auto-merge/v1", "classes": {"tests": {"paths": ["tests/**"]}}})
SWITCHES = {"new_view": {"environments": {"dev": True, "stg": False, "prd": False, "local": True}}}


def declared_world(body: str, files: list[dict[str, Any]], switches: dict[str, Any] | None = None) -> Answers:
    """A finished head whose text declares a class (ADR-1276, correction of 2026-12-16)."""
    read = world()
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = files
    read.pulls = [pull(changed_files=len(files), body=body)]
    read.files[".github/auto-merge.json"] = TESTS_CLASS
    read.files[declared.FEATURES_PATH] = json.dumps(
        {"schema": "features/v1", "features": SWITCHES if switches is None else switches}
    )
    return read


BUGFIX_FILES = [{"filename": "src/agent_hub/a.py"}, {"filename": "tests/hub/test_a.py"}]
FEATURE_FILES = [{"filename": "src/agent_hub/view.py"}, {"filename": "tests/t.py"}]
FEATURE_TEXT = "<details>\nAuto-merge class: feature_off\nFeature flag: new_view\n</details>"


def confirmed(name: str) -> tuple[str, str]:
    """The texts of a counted Review 1 and Review 2 comment that both confirm `name`."""
    return (f"First review\n<details>\nAuto-merge class confirmed: {name}\n</details>",
            f"Second review\n<details>\nAuto-merge class confirmed: {name}\n</details>")  # fmt: skip


def test_a_declared_bug_fix_and_a_switched_feature_are_classes_of_the_head(rules: Rules) -> None:
    """The owner's correction of 2026-12-16: the class the text declares and both reviews of the head confirm, with
    the hub's mechanical checks."""
    rules.bodies = confirmed("bugfix")
    built = build(declared_world("Auto-merge class: bugfix", BUGFIX_FILES))
    assert (built.facts["change_class"], built.facts["class_check"]) == ("bugfix", None)
    rules.bodies = confirmed("feature_off")
    built = build(declared_world(FEATURE_TEXT, FEATURE_FILES))
    assert (built.facts["change_class"], built.facts["class_check"]) == ("feature_off", None)
    # the same heads without the reviews' confirmation are in no class: the hub judges no kind of change
    rules.bodies = (confirmed("bugfix")[0], None)
    built = build(declared_world("Auto-merge class: bugfix", BUGFIX_FILES))
    assert (built.facts["change_class"], built.facts["class_check"]) == ("none", "class_unconfirmed")
    # the paths decide first: a tests-only head stays `tests`, whatever the text declares
    built = build(declared_world("Auto-merge class: bugfix", [{"filename": "tests/hub/test_a.py"}]))
    assert (built.facts["change_class"], built.facts["class_check"]) == ("tests", None)


def test_a_declared_class_that_does_not_hold_names_why(rules: Rules) -> None:
    rules.bodies = confirmed("bugfix")
    on = {"new_view": {"environments": {"dev": True, "stg": False, "prd": True, "local": True}}}
    for read, reason in (
        (declared_world(FEATURE_TEXT, FEATURE_FILES, on), "switch_on"),  # the switch is on in production
        (declared_world("Auto-merge class: bugfix", BUGFIX_FILES[:1]), "bugfix_without_test"),
        (declared_world("Auto-merge class: bugfix", [*BUGFIX_FILES, {"filename": "pyproject.toml"}]), "class_paths"),
    ):
        built = build(read)
        assert (built.facts["change_class"], built.facts["class_check"]) == ("none", reason)
    # a protected path is a condition of its own: the class holds, `protected` holds the merge
    read = declared_world("Auto-merge class: bugfix", [*BUGFIX_FILES, {"filename": "secret/key.py", "patch": "+"}])
    built = build(read)
    assert (built.facts["change_class"], built.facts["protected"]) == ("bugfix", True)
    # a file list that does not read is never a declared class
    read = declared_world("Auto-merge class: bugfix", BUGFIX_FILES)
    read.answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = GitHubAppError("unavailable", 502)
    built = build(read)
    assert (built.facts["change_class"], built.facts["class_check"]) == ("none", "class_paths")


def test_the_time_of_the_head(rules: Rules) -> None:
    read = world()
    read.answers[f"/repos/{REPO}/commits/{HEAD}"] = {"commit": {"committer": {"date": "2026-12-15T09:30:00Z"}}}
    assert build(read).facts["head_at"] == "2026-12-15T09:30:00.000Z"  # a later committer time
    read.answers[f"/repos/{REPO}/commits/{HEAD}"] = GitHubAppError("unavailable", 502)
    assert build(read).facts["head_at"] == "2026-12-15T09:00:00.000Z"
    read.answers[f"/repos/{REPO}/activity"] = {"not": "a list"}
    assert build(read).facts["head_at"] == "2026-12-15T20:00:00.000Z"
    read.answers[f"/repos/{REPO}/activity"] = [{"after": HEAD, "timestamp": "no time"}, "x"]
    assert build(read).facts["head_at"] == "2026-12-15T20:00:00.000Z"
    read.pulls = [pull(head={"sha": HEAD, "ref": "", "repo": {"full_name": "o/r"}})]
    assert build(read).facts["head_at"] == "2026-12-15T20:00:00.000Z"


def test_merge_methods_out_of_form_are_none(rules: Rules) -> None:
    read = world()
    read.answers[f"/repos/{REPO}/rules/branches/develop"] = {"not": "a list"}
    assert build(read).facts["merge_methods"] == []
    read.answers[f"/repos/{REPO}/rules/branches/develop"] = GitHubAppError("unavailable", 502)
    assert build(read).facts["merge_methods"] == []


STALE_NOTE = {
    "title": "ci after review 1",
    "message": f"the branch moved after the gate's check ({'d' * 40} -> {HEAD}); the new head needs its own dispatch",
}


def test_the_triage_of_a_coordinated_head(rules: Rules) -> None:
    """ADR-1467: the build of a coordinated head adds `triage` - the gate's failure of an older head on this head left
    out of `red` and `checks`, which the gate rules hold like `checks` -; auto-merge's own facts stay as they are, and
    a build without `triage` reads no annotation."""
    read = world()
    base = f"/repos/{REPO}"
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_("check", "failure", ident=21), run_("check", ident=22)]
    }
    read.answers[f"{base}/check-runs/21/annotations"] = [STALE_NOTE]
    built = asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True))
    assert (built.facts["red_checks"], built.facts["checks"]) == (True, "failure")
    assert built.facts["triage"] == {"stale": 1, "red": False, "checks": "success", "rerun": [], "going": False}
    rules.light = False
    built = asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True))
    assert built.facts["triage"]["checks"] == "failure"
    rules.light, rules.gate = True, False
    built = asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True))
    assert built.facts["triage"]["checks"] == "failure"
    rules.gate = True
    read.answers[f"{base}/actions/runs"] = GitHubAppError("unavailable", 502)  # the required workflows do not read
    built = asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True))
    assert built.facts["triage"]["checks"] == "failure"
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = GitHubAppError("unavailable", 502)
    assert "triage" not in asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True)).facts
    assert build(world()).facts == EXPECTED  # without the mode: no triage, no annotation read


def _with_rows(state: str, *, check: str = "success") -> Answers:
    read = world()
    base = f"/repos/{REPO}"
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = {"check_runs": [run_("check", check, ident=22)]}
    read.answers[f"{base}/check-runs/22/annotations"] = []
    read.answers[f"{base}/commits/{HEAD}/status"] = {"statuses": [{"context": checks.HEAVY_ROWS, "state": state}]}
    return read


def _built(read: Answers) -> dict[str, Any]:
    return asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=True)).facts


def test_the_rows_of_the_heavy_runs_hold_the_head_and_are_no_light_check(rules: Rules) -> None:
    """ADR-3478, on a head that owes no verdict of a run (`heavyrows`): the red status holds Ready and the merge like
    every other one, and `light_alone` and the triage say how the light checks stand without it. The gate is red for
    the rows as well, so it changes neither."""
    rules.gate = False
    found = _built(_with_rows("failure"))
    assert (found["checks"], found["red_checks"]) == ("failure", True)
    assert found[checks.LIGHT_ALONE] == {"red": False, "checks": "success"}
    assert (found["triage"]["red"], found["triage"]["checks"]) == (False, "success")
    red = _built(_with_rows("failure", check="failure"))[checks.LIGHT_ALONE]
    assert red == {"red": True, "checks": "failure"}
    pending = _built(_with_rows("pending"))
    assert pending[checks.LIGHT_ALONE] == {"red": False, "checks": "success"}
    assert (found[checks.ROWS], pending[checks.ROWS]) == ("failure", "pending")
    rules.light = False
    found = _built(_with_rows("failure"))
    assert (found[checks.LIGHT_ALONE]["checks"], found["triage"]["checks"]) == ("failure", "failure")
    rules.gate = rules.light = True
    found = _built(_with_rows("success"))
    assert checks.LIGHT_ALONE not in found
    assert (found["checks"], found["red_checks"]) == ("success", False)


def test_the_light_checks_alone_fail_closed_on_an_unread_list() -> None:
    rows = [{"context": checks.HEAVY_ROWS, "state": "failure"}]
    found = checks.light_alone([], rows, frozenset(), None, "success", leave_out=frozenset(), rows="failure")
    assert found == {checks.LIGHT_ALONE: {"red": False, "checks": "failure"}}


@pytest.mark.parametrize(
    ("facts", "state"),
    [
        ({checks.ROWS: "success"}, "success"),
        ({checks.ROWS: "failure"}, "failure"),
        ({checks.ROWS: "open"}, "open"),
        ({checks.ROWS: "pending"}, "pending"),
        ({checks.ROWS: "green"}, "pending"),
        ({}, "pending"),  # an earlier build that saw no rows status
        ({checks.LIGHT_ALONE: {"red": False, "checks": "success"}}, "pending"),
        ({checks.LIGHT_ALONE: {"red": False, "checks": "success", "rows": "failure"}}, "pending"),
    ],
)
def test_facts_that_name_no_state_of_the_rows_are_no_success(facts: dict[str, Any], state: str) -> None:
    """Review 2 of #3595: facts of an earlier build said nothing of the rows and looked like rows found complete."""
    assert checks.rows_state(facts) == state


def test_a_repository_the_hub_gates_runs_agent_ci_s_merge_gate(rules: Rules, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #1938 at ab9f92d: no device merges an auto-merge attempt since WP-29a, so the device's own gate
    right before its merge call is gone; the build runs agent CI's merge gate with the declared account for a
    repository of `MERGE_GATE`, and a head it holds has `checks` `failure`, which the merge executor refuses."""
    assert build(world()).facts == EXPECTED
    assert rules.gated == [{}]  # an undeclared repository: the gate holds nothing, as before
    monkeypatch.setattr(hubfacts, "MERGE_GATE", {REPO.lower(): "ci-app[bot]"})
    rules.gated.clear()
    held = build(world())
    assert rules.gated == [{"gated": True, "login": "ci-app[bot]"}]
    assert held.facts == {**EXPECTED, "checks": "failure"}
    rules.gate_lets = True
    assert build(world()).facts == EXPECTED


def test_a_repository_that_waits_for_the_app_must_name_a_light_check(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2869: "no checks" is no pass in a repository of a second organization."""
    assert {"21gifts/app", "21gifts/api"} == hubfacts.NAMED_LIGHT
    build(world())
    monkeypatch.setattr(hubfacts, "NAMED_LIGHT", frozenset({REPO.lower()}))
    build(world())
    assert rules.named == [False, True]


def test_the_rule_modules_are_the_interfaces_names() -> None:
    """`_rules` imports exactly the modules of the interface (`rules.__init__`), each by its name."""
    assert hubfacts.RULE_MODULES == ("gate", "guard", "guard_config", "migrations", "policy", "text")


@pytest.mark.parametrize(
    "hold",
    [
        {"state": "none", "holder": None, "else": "none"},
        {"state": "held", "holder": 4242, "else": "none"},
        {"state": "unavailable", "holder": None, "else": "unavailable"},
    ],
)
def test_the_kept_fact_of_a_persons_hold_for_ready(rules: Rules, hold: dict[str, Any]) -> None:
    """WP-29b after ADR-1905: the hub keeps a person's hold as the Ready rule reads it (`rules.guard.guarded`,
    `draft_hold.ready_hold`, with the account that decided it), whatever the trusted guard file's lifecycle says."""
    rules.ready_hold = hold
    lifecycle = cast(dict[str, Any], CONFIG["lifecycle"])
    rules.config = {**CONFIG, "lifecycle": {**lifecycle, "enabled": True, "auto_ready": True}}
    assert build(world()).facts[hubfacts.READY_HOLD] == hold


def test_a_pull_request_whose_task_fell_back_asks_the_guard_to_count_the_base_model(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 amendment of 2026-12-23: `build` with `fell_back` asks the guard to count a Review 2 of the base's
    model as well (`rules.guard.guarded`, `fell_back`), the facts of the merge executor, auto-merge and Ready; without
    it the guard is asked as before, so the facts of every other pull request are unchanged."""
    asked: list[dict[str, Any]] = []

    async def guarded(*_: Any, **named: Any) -> Any:
        asked.append(named)
        return SimpleNamespace(
            draft_hold="none", review1="clean", review2="clean", bodies=rules.bodies, ready_hold=rules.ready_hold
        )

    modules = rules.modules()
    monkeypatch.setattr(hubfacts, "_rules", lambda: {**modules, "guard": SimpleNamespace(guarded=guarded)})
    asyncio.run(hubfacts.build(world(), REPO, NUMBER, protected=(".github/workflows/**",), now=NOW, fell_back=True))
    build(world())
    assert asked == [{"fell_back": True}, {}]


def test_the_switch_finding_classes_asks_the_guard_to_read_merge_blockers(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2294 (D3): `build` with `classes` (the switch `finding_classes` on) asks the guard to read a v2
    Review 2 by its `merge_blockers` (`rules.guard.guarded`, `classes`); without it the guard is asked as before."""
    asked: list[dict[str, Any]] = []

    async def guarded(*_: Any, **named: Any) -> Any:
        asked.append(named)
        return SimpleNamespace(
            draft_hold="none", review1="clean", review2="clean", bodies=rules.bodies, ready_hold=rules.ready_hold
        )

    modules = rules.modules()
    monkeypatch.setattr(hubfacts, "_rules", lambda: {**modules, "guard": SimpleNamespace(guarded=guarded)})
    protected = (".github/workflows/**",)
    asyncio.run(hubfacts.build(world(), REPO, NUMBER, protected=protected, now=NOW, classes=True))
    asyncio.run(hubfacts.build(world(), REPO, NUMBER, protected=protected, now=NOW, fell_back=True, classes=True))
    build(world())
    assert asked == [{"classes": True}, {"fell_back": True, "classes": True}, {}]


def test_the_kept_fact_whether_the_review_2_model_was_decided(rules: Rules) -> None:
    """Review 2 of #1939: the guard's reader counts a Review 2 of any model while the approval policy does not load
    (`rules.guard._model`); the build keeps that, so the Ready rule refuses `review_unreadable`."""
    assert build(world()).facts[hubfacts.REVIEW2_MODEL_READ] is True
    rules.policy_loads = False
    assert build(world()).facts[hubfacts.REVIEW2_MODEL_READ] is False
