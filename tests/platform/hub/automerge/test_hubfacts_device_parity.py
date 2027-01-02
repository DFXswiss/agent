"""The hub's build of the facts against the device's read of them, fact by fact (ADR-1316 P5, decision A).

The same GitHub - one recorded world (`World`) - answers the device's `agent_runner.github.automerge.read_facts`
through its client (`DeviceClient`) and the hub's `agent_hub.automerge.hubfacts.build` through the reader's read
(`HubRead`); every fact both build must be equal, in a world where every condition holds and in one variation per fact.
Only the facts the hub does not build differ by design: the device's keys (`head_key`, `facts_key`, HMACs under the
workgroup key) and `criteria` (decision A: enforced under the merge lock), and the approvals of the merge account,
which the hub cannot tell (sealed) and the device never counted. This test lives as long as the device's read does: it
is deleted with `read_facts` once the device carries out orders only."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automerge import check_details, holds, hubfacts, rulesrelease
from agent_hub.automerge.rules import checks
from agent_hub.automerge.store import PROTECTED_PATHS
from agent_hub.operations.releases import RELEASE_BASES, RELEASE_HEADS
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache
from agent_runner.operations.settings import WorkgroupSettings
from tests.platform.hub.automerge.rules import device_original as automerge
from tests.platform.runner.github.run10_kit import NoGit

REPO = "DFXswiss/app"
NUMBER = 5
HEAD = "a" * 40
MERGE = "c" * 40
BASE = "d" * 40
GUARD = "github-actions[bot]"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
LEFT_OUT = ("head_key", "facts_key", "criteria", "named_checks")
"""The facts only the device's read has (module docstring); `named_checks`, a link's fact, the hub decides from the
lists it keeps (`hubfacts.facts_of`, proved in `test_hubfacts_build.py`)."""


class Missing(Exception):
    """GitHub's `404` of a path the world does not hold."""


class Broken(Exception):
    """GitHub's `502` of a read: each side's client raises its own error of it."""


def _query(path: str, params: Mapping[str, Any] | None) -> str:
    """The key of a read: the path with its parameters that select an answer (paging is no selection)."""
    kept = {key: value for key, value in (params or {}).items() if key not in ("per_page", "page")}
    return path if not kept else path + "?" + "&".join(f"{key}={kept[key]}" for key in sorted(kept))


@dataclass
class World:
    """GitHub as one record: `answers` for a `GET` (by `_query`), `lists` for a list (an unknown list is empty),
    `files` the files of a branch `(path, ref)`."""

    answers: dict[str, Any] = field(default_factory=dict)
    lists: dict[str, Any] = field(default_factory=dict)
    files: dict[tuple[str, str], str] = field(default_factory=dict)

    def get(self, path: str, params: Mapping[str, Any] | None) -> Any:
        marker = f"/repos/{REPO}/contents/"
        if path.startswith(marker):
            name, ref = path.removeprefix(marker), str((params or {}).get("ref"))
            text = self.files.get((name, ref))
            if text is None and name == ".github":
                # the listing of `.github` as GitHub's contents API answers it (the text rule reads it ahead of
                # package S6 of ADR-2032, which later replaces this read by the mirror)
                below = sorted({p.split("/")[1] for p, r in self.files if r == ref and p.startswith(".github/")})
                if below:
                    return [{"name": entry, "path": f".github/{entry}"} for entry in below]
            if text is None:
                raise Missing(path)
            return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        for key in (_query(path, params), path):
            if key in self.answers:
                found = self.answers[key]
                if isinstance(found, BaseException):
                    raise found
                return found
        raise Missing(path)

    def items(self, path: str, params: Mapping[str, Any] | None, key: str | None) -> list[Any]:
        for name in (_query(path, params), path):
            if name in self.lists:
                found = self.lists[name]
                if isinstance(found, BaseException):
                    raise found
                return list(found)
        return []


@dataclass
class Answer:
    data: Any
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


class DeviceClient(NoGit):
    """The device's GitHub client on the world (`GitHubClient`'s `request`, `items` and the guard's attributes)."""

    api_url = "https://api.github.com"
    company_app = "merge-app"
    bot_id = 900

    def __init__(self, world: World) -> None:
        self.world = world
        self.cache_key, self.cache = "parity", ResponseCache()  # what the device keeps of missing files (`absent`)

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None, **_: Any) -> Answer:
        if method != "GET":
            raise GitHubError("not_found", status=404)
        try:
            return Answer(self.world.get(path, params))
        except Missing:
            raise GitHubError("not_found", status=404) from None
        except Broken:
            raise GitHubError("server_error", status=502) from None

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100, query: Any = None) -> list[Any]:
        try:
            return self.world.items(path, query, key)
        except Broken:
            raise GitHubError("server_error", status=502) from None

    async def graphql_read(self, query: str, variables: Any) -> Any:
        raise GitHubError("not_found", status=404)


class HubRead:
    """The hub reader's read (`rules.read.GitHubRead`) on the world."""

    def __init__(self, world: World) -> None:
        self.world = world

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        try:
            return self.world.get(path, params)
        except Missing:
            raise GitHubAppError("not_found") from None
        except Broken:
            raise GitHubAppError("unavailable") from None

    async def items(
        self, path: str, *, key: str | None = None, params: Mapping[str, Any] | None = None, max_pages: int = 10
    ) -> list[Any]:
        try:
            return self.world.items(path, params, key)
        except Broken:
            raise GitHubAppError("unavailable") from None

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        try:
            data = self.world.get(f"/repos/{repo}/contents/{path}", {"ref": ref})
        except Missing:
            return None
        except Broken:
            raise GitHubAppError("unavailable") from None
        return base64.b64decode(data["content"]).decode()


CONFIG: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": [], "exclude": ["main"], "default": "enforce"},
    "auto_merge": {"bases": ["develop"], "protected_paths": ["deploy/**"]},
}
CLASSES = {"schema": "auto-merge/v1", "classes": {"markdown": ["**/*.md"], "tests": ["tests/**"]}}


def pull(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "number": NUMBER,
        "state": "open",
        "merged": False,
        "draft": False,
        "mergeable": True,
        "mergeable_state": "clean",
        "changed_files": 1,
        "merge_commit_sha": MERGE,
        "title": "Feature",
        "body": "EN:\nThe feature.",
        "user": {"id": 3, "login": "dev-one", "type": "User"},
        "labels": [],
        "created_at": "2026-12-11T09:00:00Z",
        "head": {"sha": HEAD, "ref": "feature-x", "repo": {"full_name": REPO}},
        "base": base("develop"),
    }
    found.update(changes)
    return found


def base(ref: str) -> dict[str, Any]:
    return {"ref": ref, "sha": BASE, "repo": {"full_name": REPO, "default_branch": "main", "private": False}}


def world(**changes: Any) -> World:
    """A world in which every condition of the head holds; `changes` replace answers (`answers`, `lists`, `files`)."""
    found = World(
        answers={
            f"/repos/{REPO}/pulls/{NUMBER}": pull(),
            f"/repos/{REPO}": {"default_branch": "main", "allow_merge_commit": True, "allow_squash_merge": True},
            f"/repos/{REPO}/rules/branches/develop": [],
            f"/repos/{REPO}/commits/{HEAD}/status": {
                "sha": HEAD,
                "statuses": [
                    {"context": "A38 / report (develop)", "state": "success"},
                    {"context": "agent/migrations", "state": "success"},
                ],
                "total_count": 2,
            },
            f"/repos/{REPO}/commits/{MERGE}/status": {"sha": MERGE, "statuses": [], "total_count": 0},
            f"/repos/{REPO}/commits/{HEAD}": {"commit": {"committer": {"date": "2026-12-11T10:00:00Z"}}},
            f"/repos/{REPO}/activity?ref=refs/heads/feature-x": [{"after": HEAD, "timestamp": "2026-12-11T10:00:00Z"}],
            f"/repos/{REPO}/collaborators/person/permission": {"permission": "write", "role_name": "write"},
        },
        lists={
            f"/repos/{REPO}/pulls/{NUMBER}/files": [{"filename": "src/app.py", "status": "modified"}],
            f"/repos/{REPO}/pulls/{NUMBER}/reviews": [
                {"id": 1, "user": {"login": "person"}, "state": "APPROVED", "commit_id": HEAD}
            ],
            f"/repos/{REPO}/commits/{HEAD}/check-runs": [
                {"name": "lint", "status": "completed", "conclusion": "success"}
            ],
            f"/repos/{REPO}/commits/{MERGE}/check-runs": [
                {"name": "test", "status": "completed", "conclusion": "success"}
            ],
            f"/repos/{REPO}/commits/{HEAD}/statuses": [
                {"context": "A38 / report (develop)", "state": "success", "creator": {"login": GUARD}},
                {"context": "agent/migrations", "state": "success", "creator": {"login": GUARD}},
            ],
        },
        files={
            (".github/pr-guard.json", "main"): json.dumps(CONFIG),
            (".github/auto-merge.json", "main"): json.dumps(CLASSES),
        },
    )
    for name, value in changes.items():
        getattr(found, name).update(value)
    return found


SETTINGS = WorkgroupSettings(frozenset(), (), False)
TARGET = automerge.Target("wg", 1, "t" * 43, "task", "session", REPO, NUMBER, automerge.keys_of(bytes(32)))
ORDER = automerge.Order("identity", PROTECTED_PATHS, frozenset(RELEASE_BASES), (), None, by_class=True, finished=True)
NAMES = (frozenset(RELEASE_BASES), frozenset(RELEASE_HEADS))


def device_facts(found: World) -> dict[str, Any] | str:
    """The device's facts of the world's head (its keys and `criteria` left out), or the name of its failure."""

    async def read() -> Any:
        return await automerge.read_facts(
            DeviceClient(found),  # type: ignore[arg-type]
            pool=None,
            settings=SETTINGS,
            target=TARGET,
            order=ORDER,
            gate=None,
            names=NAMES,
        )

    try:
        facts = asyncio.run(read()).facts
    except (GitHubError, automerge.Unread, automerge.Moved) as error:
        return type(error).__name__
    return {name: value for name, value in facts.items() if name not in LEFT_OUT}


def hub_facts(found: World) -> dict[str, Any] | str:
    """The hub's facts of the world's head, or the name of its failure."""

    async def build() -> Any:
        return await hubfacts.build(HubRead(found), REPO, NUMBER, protected=PROTECTED_PATHS, now=NOW)

    try:
        return dict(asyncio.run(build()).facts)
    except (GitHubAppError, hubfacts.Unbuilt, hubfacts.Moved) as error:
        return type(error).__name__


FAILED = {"GitHubError": "failed", "Unread": "failed", "Moved": "moved", "GitHubAppError": "failed"}
FAILED.update({"Unbuilt": "failed"})


def same(found: World) -> None:
    device, hub = device_facts(found), hub_facts(found)
    if isinstance(device, str) or isinstance(hub, str):
        assert (FAILED.get(str(device), device), FAILED.get(str(hub), hub)) == ("failed", "failed") or device == hub
        return
    compared = sorted(device)
    if device["draft_hold"] == "unavailable":
        # the guard's readers failed on the device, so it knows no merge account and counts no approval at all
        # (`automerge.writers`); the hub never knows the merge account (sealed) and leaves out every bot's approval
        # instead (`hubfacts._approvals`) - the one difference by design
        compared.remove("approvals")
    assert {name: device.get(name) for name in compared} == {name: hub.get(name) for name in compared}
    # `class_check` is the hub's own (the declared classes of the owner's correction of 2026-12-16, which no device
    # ever read): the hub names no reason for a text that declares nothing, as in these worlds
    assert hub.get("class_check") is None
    # `fork_approval` is the hub's own as well (ADR-1661 step 5): the facts the approval of a fork's held runs needs,
    # which auto-merge's decision does not read and no device ever built; so are the Ready rule's facts (WP-29b,
    # ADR-1939), which the device judged in its own Ready rule, never in its facts of auto-merge, the details of the
    # checks the tree of the merge conditions shows, and what the lifecycle still waits for by name and GitHub's
    # two answers on the merge, for the release page alone (ADR-1821 section 12), and the earlier pull requests the text
    # names (ADR-695, addendum of 2026-12-25), and whether the text has both summary blocks, which Ready alone asks,
    # with the version of the text check, which the pull request watch alone asks (ADR-702, amendment of 2026-12-26),
    # and that a check has no result yet, which the coordinator's wait alone asks (ADR-3478), and whether the head
    # changes workflow files, which the merge writer's token alone asks (ADR-1759 section 3), and what the changed files
    # are of the repository's rules documents and whether the release automation opened the pull request (ADR-4767)
    own = {hubfacts.SUMMARY_BOTH, hubfacts.TEXT_CHECK, hubfacts.WORKFLOWS}
    own |= {"class_check", hubfacts.FORK_APPROVAL, hubfacts.READY_HOLD, hubfacts.REVIEW2_MODEL_READ, check_details.KEY}
    own |= {hubfacts.LIGHT_UNREAD, hubfacts.MIGRATIONS_UNREAD, hubfacts.CHANGES_BY, hubfacts.CHANGES_UNREAD}
    own |= {
        hubfacts.MIGRATIONS_SHOWN,  # what a page shows, for no decision
        checks.ROWS,
        checks.RUNNING,
        checks.WORKFLOW_RED,
        checks.UNREAD,
        checks.LIFECYCLE_OPEN,
        checks.IGNORED,
        hubfacts.GITHUB_MERGE,
        holds.AFTER_PULLS,
        rulesrelease.RULES_FILES,
        rulesrelease.AUTOMATION,
    }
    assert set(hub) - own <= set(device), sorted(set(hub) - set(device))
    assert hub[rulesrelease.AUTOMATION] is False  # a person opened the pull request of these worlds
    assert hub[hubfacts.READY_HOLD]["state"] in ("none", "held", "unavailable")


@pytest.fixture(autouse=True)
def _device_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The device's clock is the hub's `now`: a head without a push time is the time of the read on both sides."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return NOW

    monkeypatch.setattr(automerge, "datetime", Clock)


def test_every_fact_of_a_head_whose_conditions_hold_is_the_same() -> None:
    device = device_facts(world())
    assert isinstance(device, dict), device
    assert (device["open"], device["checks"], device["approvals"]) == (True, "success", 1)
    same(world())


RULES_TEXT = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
KEPT_BODY = (
    "EN:\nThe feature.\n\n## Production impact\n\n- Running processes: the feature runs.\n"
    "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
    "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
    "## Depends on\n\n- Companion PRs: none - it ships alone.\n"
    "- PRs touching the same files or functions: none - no other open change.\n- Merge order: any.\n"
)
"""A text that keeps the rule as far as it holds a merge: it has no German block, which only Ready asks."""
HEAD_RUNS = f"/repos/{REPO}/commits/{HEAD}/check-runs"
STATUSES = f"/repos/{REPO}/commits/{HEAD}/statuses"
FILES = f"/repos/{REPO}/pulls/{NUMBER}/files"
REVIEWS = f"/repos/{REPO}/pulls/{NUMBER}/reviews"
PULL = f"/repos/{REPO}/pulls/{NUMBER}"


@pytest.mark.parametrize(
    "changes",
    [
        # the pull request itself
        {"answers": {PULL: pull(draft=True)}},
        {"answers": {PULL: pull(state="closed")}},
        {"answers": {PULL: pull(mergeable=False, mergeable_state="dirty")}},
        {"answers": {PULL: pull(mergeable_state="unstable")}},
        {"answers": {PULL: pull(head={"sha": HEAD, "ref": "feature-x", "repo": {"full_name": "fork/app"}})}},
        {"answers": {PULL: pull(head={"sha": HEAD, "ref": "feature-x", "repo": None})}},
        {"answers": {PULL: pull(base=base("main"))}},
        {"answers": {PULL: pull(base=base("staging"))}},
        {"answers": {PULL: pull(head={"sha": HEAD, "ref": "develop", "repo": {"full_name": REPO}})}},
        {"answers": {PULL: pull(base=base("x"))}},
        {"answers": {PULL: pull(head={"sha": "not a sha", "ref": "f", "repo": {"full_name": REPO}})}},
        # the trusted configuration
        {"files": {(".github/pr-guard.json", "main"): "not json"}},
        {"files": {(".github/pr-guard.json", "main"): json.dumps({**CONFIG, "auto_merge": {"bases": ["x"]}})}},
        # checks, statuses and the guard
        {"lists": {HEAD_RUNS: [{"name": "lint", "status": "completed", "conclusion": "failure"}]}},
        {"lists": {HEAD_RUNS: [{"name": "lint", "status": "in_progress", "conclusion": None}]}},
        {"lists": {HEAD_RUNS: []}},
        {"lists": {STATUSES: []}},
        {"lists": {STATUSES: [{"context": "A38 / report (develop)", "state": "failure", "creator": {"login": GUARD}}]}},
        {"lists": {STATUSES: [{"context": "A38 / report (develop)", "state": "success", "creator": {"login": "x"}}]}},
        {"lists": {STATUSES: [{"context": "agent/migrations", "state": "failure", "creator": {"login": GUARD}}]}},
        # the changed paths, the protected paths and the classes
        {"lists": {FILES: [{"filename": ".github/workflows/ci.yml", "status": "modified"}]}},
        {"lists": {FILES: [{"filename": "deploy/x.yml", "status": "modified"}]}},
        {"lists": {FILES: [{"filename": "README.md", "status": "modified"}]}},
        {"lists": {FILES: [{"filename": "tests/test_x.py", "status": "modified"}]}},
        {"lists": {FILES: [{"filename": "new.md", "previous_filename": "src/a.py", "status": "renamed"}]}},
        {"answers": {PULL: pull(changed_files=3000)}},
        # reviews and approvals
        {"lists": {REVIEWS: [{"id": 1, "user": {"login": "person"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD}]}},
        {"lists": {REVIEWS: [{"id": 1, "user": {"login": "person"}, "state": "APPROVED", "commit_id": "b" * 40}]}},
        {"lists": {REVIEWS: [{"id": 1, "user": {"login": "reader"}, "state": "APPROVED", "commit_id": HEAD}]}},
        {"lists": {REVIEWS: []}},
        # the merge methods
        {"answers": {f"/repos/{REPO}": {"default_branch": "main", "allow_merge_commit": False}}},
        {
            "answers": {
                f"/repos/{REPO}/rules/branches/develop": [
                    {"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}
                ]
            }
        },
        {"answers": {f"/repos/{REPO}/rules/branches/develop": Broken()}},
        # the rule of the pull request text (this repository's own CONTRIBUTING.md): a text without its sections
        # breaks it, a Markdown-only change needs only the summary
        {"files": {("CONTRIBUTING.md", "develop"): RULES_TEXT}},
        {"files": {(".github/CONTRIBUTING.md", "develop"): RULES_TEXT}},
        {
            "files": {("CONTRIBUTING.md", "develop"): RULES_TEXT},
            "lists": {FILES: [{"filename": "README.md", "status": "modified"}]},
        },
        {
            "files": {("CONTRIBUTING.md", "develop"): RULES_TEXT},
            "answers": {PULL: pull(title="01a27b1e - Feature", body=KEPT_BODY)},
        },
        # reads that fail: each fact its failing value on both sides
        {"lists": {HEAD_RUNS: Broken()}},
        {"lists": {STATUSES: Broken()}},
        {"lists": {FILES: Broken()}},
        {"lists": {REVIEWS: Broken()}},
        {"answers": {f"/repos/{REPO}/commits/{HEAD}/status": Broken()}},
        {"answers": {f"/repos/{REPO}/collaborators/person/permission": Broken()}},
        {"files": {}, "answers": {f"/repos/{REPO}/activity?ref=refs/heads/feature-x": Broken()}},
        # the time of the head
        {"answers": {f"/repos/{REPO}/activity?ref=refs/heads/feature-x": []}},
    ],
)
def test_each_fact_that_changes_is_the_same(changes: dict[str, Any]) -> None:
    """One variation per fact: the device's read and the hub's build agree on every fact both build."""
    found = world(**changes)
    same(found)


def test_the_wording_of_the_text_is_judged_alike() -> None:
    """The fact `wording` of this repository's own rule: a text without its sections breaks it on both sides, a text
    that answers every line keeps it (the hub reads the rule and the files itself, `hubfacts.text_keeps`)."""
    rule = {("CONTRIBUTING.md", "develop"): RULES_TEXT}
    broken = world(files=rule)
    kept = world(files=rule, answers={PULL: pull(title="01a27b1e - Feature", body=KEPT_BODY)})
    for side in (device_facts, hub_facts):
        assert [side(found)["wording"] for found in (broken, kept)] == [False, True]  # type: ignore[index]


@dataclass
class Moving(World):
    """A world whose head moves after the first read of the pull request."""

    reads: int = 0

    def get(self, path: str, params: Mapping[str, Any] | None) -> Any:
        if path == PULL:
            self.reads += 1
            moved = {"sha": "b" * 40, "ref": "feature-x", "repo": {"full_name": REPO}}
            return pull() if self.reads == 1 else pull(head=moved)
        return super().get(path, params)


def test_a_head_that_moves_during_the_read_has_no_facts_on_either_side() -> None:
    for side in (device_facts, hub_facts):
        base = world()
        found = Moving(answers=base.answers, lists=base.lists, files=base.files)
        assert side(found) == "Moved"
