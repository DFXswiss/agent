"""The memo of the hub's facts read (`hubfacts.AppRead`, incident of 2026-12-22; its REST read over the App client is
`test_hubfacts_read.py`): one instance serves the builds of one pass and gives an answer it read in the last `MEMO_S`
again without a request, so the rules of a build and the builds of a repository do not ask GitHub for the same answer
again; the build's last read of the pull request always asks (`AppRead.fresh`).

Red on the old state: every read of a build was a request - the same pull request, its files and the checks of its
head several times per build, and the same repository, branch rules and files of the base for every build of a pass."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.automerge import hubfacts, standing
from agent_hub.automerge.rules import methods
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer, RestAnswer
from tests.platform.hub.automerge.test_hubfacts_build import EXPECTED, NOW, NUMBER, REPO, Rules, pull, rules, world

__all__ = ["rules"]


@dataclass
class Clock:
    """The reader's clock (`context.clock`), set in seconds."""

    now: float = 1000.0

    def __call__(self) -> datetime:
        return datetime.fromtimestamp(self.now, UTC)


@dataclass
class FakeApp:
    """The reader's App client as `AppRead` uses it (`rest`): answers by path, a failure where it is an exception;
    every call is recorded."""

    answers: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, tuple[tuple[str, str], ...]]] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.calls.append((path, tuple(sorted((name, str(value)) for name, value in (params or {}).items()))))
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return RestAnswer(found)


def read(app: FakeApp, clock: Clock | None = None) -> hubfacts.AppRead:
    return hubfacts.AppRead(app, clock or Clock())  # type: ignore[arg-type]


def test_the_same_answer_is_read_once_within_the_memo_and_given_as_a_copy() -> None:
    app = FakeApp({"/repos/o/r": {"default_branch": "develop", "list": [1]}})
    clock = Clock()
    found = read(app, clock)
    first = asyncio.run(found.get("/repos/o/r"))
    first["list"].append(2)  # a caller's change reaches no other caller
    assert asyncio.run(found.get("/repos/o/r")) == {"default_branch": "develop", "list": [1]}
    assert len(app.calls) == 1
    assert found.asked == 1
    asyncio.run(found.get("/repos/o/r", {"page": 2}))  # another query is another answer
    assert len(app.calls) == 2
    clock.now += hubfacts.MEMO_S
    asyncio.run(found.get("/repos/o/r"))  # the memo ran out: asked again
    assert len(app.calls) == 3


GRAPHQL_SETTINGS = {"mergeCommitAllowed": False, "squashMergeAllowed": True, "rebaseMergeAllowed": True}
SQUASH_OR_REBASE = {"allow_merge_commit": False, "allow_squash_merge": True, "allow_rebase_merge": True}


@dataclass
class SettingsApp(FakeApp):
    """GitHub for a token without write access: REST names no merge setting, GraphQL answers `settings`."""

    settings: Any = None
    queries: list[tuple[str, Any]] = field(default_factory=list)

    async def graphql(self, query: str, variables: Any = None) -> GraphQLAnswer:
        self.queries.append((query, variables))
        if isinstance(self.settings, Exception):
            raise self.settings
        return GraphQLAnswer({"repository": self.settings})


def settings_app(settings: Any, rules: Any = ()) -> SettingsApp:
    return SettingsApp(
        {"/repos/o/r": {"default_branch": "develop"}, "/repos/o/r/rules/branches/develop": list(rules)},
        settings=settings,
    )


def test_the_merge_settings_rest_hides_come_from_graphql_once_for_all_builds() -> None:
    """DFXswiss/packages#423 and DFXswiss/backend#7243 on 2026-12-27: the reader's token sees no merge setting and no
    rule of the base names the methods. Red on the old state: no method, so the hub merged none of them."""
    app, clock, stands = settings_app(GRAPHQL_SETTINGS), Clock(), standing.Standing()
    for _ in range(3):  # a build each
        found = hubfacts.AppRead(app, clock, stands=stands)  # type: ignore[arg-type]
        assert asyncio.run(hubfacts.merge_methods(found, "o/r", "develop")) == ["squash", "rebase"]
    assert app.queries == [(methods.SETTINGS_QUERY, {"owner": "o", "name": "r"})]
    clock.now += standing.STANDS_S + 1
    again = hubfacts.AppRead(app, clock, stands=stands)  # type: ignore[arg-type]
    assert asyncio.run(hubfacts.merge_methods(again, "o/r", "develop")) == ["squash", "rebase"]
    assert len(app.queries) == 2


def test_a_rule_of_the_base_still_narrows_the_settings_of_graphql() -> None:
    rule = {"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge", "squash"]}}
    assert asyncio.run(hubfacts.merge_methods(read(settings_app(GRAPHQL_SETTINGS, [rule])), "o/r", "develop")) == [
        "squash"
    ]


@pytest.mark.parametrize(
    ("refusal", "allowed"),
    [
        ("Upgrade to GitHub Pro or make this repository public to enable this feature.", ["squash", "rebase"]),
        ("Resource not accessible by integration", []),
        (None, []),
    ],
)
def test_a_repository_whose_plan_knows_no_rules_is_decided_by_its_settings(
    refusal: str | None, allowed: list[str]
) -> None:
    """DFXswiss/backend#7334 on 2026-12-28, private on GitHub Free. Red before: its rules counted as unread, so the hub
    found no merge method there, ever. Any other `403` still says nothing."""
    app = settings_app(GRAPHQL_SETTINGS)
    app.answers["/repos/o/r/rules/branches/develop"] = GitHubAppError("forbidden", 403, message=refusal)
    assert asyncio.run(hubfacts.merge_methods(read(app), "o/r", "develop")) == allowed


@pytest.mark.parametrize(
    "settings",
    [None, {}, {**GRAPHQL_SETTINGS, "mergeCommitAllowed": None}, GitHubAppError("unavailable", 502)],
    ids=["no_repository", "empty", "partial", "failed"],
)
def test_without_the_settings_the_rules_of_the_base_decide_alone(settings: Any) -> None:
    rule = {"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}
    assert asyncio.run(hubfacts.merge_methods(read(settings_app(settings)), "o/r", "develop")) == []
    assert asyncio.run(hubfacts.merge_methods(read(settings_app(settings, [rule])), "o/r", "develop")) == ["squash"]


def test_a_hold_of_the_budget_ends_the_build_also_at_the_settings() -> None:
    with pytest.raises(GitHubAppError, match="throttled"):
        asyncio.run(hubfacts.merge_methods(read(settings_app(GitHubAppError("throttled"))), "o/r", "develop"))


def test_settings_rest_names_are_never_asked_again() -> None:
    app = settings_app(GRAPHQL_SETTINGS)
    app.answers["/repos/o/r"] = {**SQUASH_OR_REBASE, "allow_rebase_merge": False}
    assert asyncio.run(hubfacts.merge_methods(read(app), "o/r", "develop")) == ["squash"]
    assert app.queries == []


def test_the_settings_out_of_form() -> None:
    assert methods.settings(GRAPHQL_SETTINGS) == SQUASH_OR_REBASE
    odds: list[Any] = [None, [], {"mergeCommitAllowed": True}, {**GRAPHQL_SETTINGS, "squashMergeAllowed": "yes"}]
    for odd in odds:
        with pytest.raises(ValueError, match="out of form"):
            methods.settings(odd)
    assert methods.hidden({"allow_merge_commit": None})
    assert not methods.hidden(SQUASH_OR_REBASE)
    assert not methods.hidden("no repository")


def test_fresh_always_asks_github() -> None:
    app = FakeApp({"/repos/o/r/pulls/7": {"head": {"sha": "a" * 40}}})
    found = read(app)
    asyncio.run(found.get("/repos/o/r/pulls/7"))
    asyncio.run(found.fresh("/repos/o/r/pulls/7"))
    asyncio.run(found.fresh("/repos/o/r/pulls/7"))
    assert len(app.calls) == 3
    assert found.asked == 3


def test_a_missing_file_is_kept_and_any_other_failure_is_asked_again() -> None:
    app = FakeApp(
        {
            "/repos/o/r/contents/.github/auto-merge.json": GitHubAppError("not_found", 404),
            "/repos/o/r/rules/branches/develop": GitHubAppError("rate_limited", 403),
        }
    )
    found = read(app)
    assert asyncio.run(found.file("o/r", ".github/auto-merge.json", "develop")) is None
    assert asyncio.run(found.file("o/r", ".github/auto-merge.json", "develop")) is None
    assert len(app.calls) == 1
    for _ in range(2):
        with pytest.raises(GitHubAppError, match="rate_limited"):
            asyncio.run(found.get("/repos/o/r/rules/branches/develop"))
    assert len(app.calls) == 3  # a hold of the budget is never kept


def test_a_git_blob_is_never_kept() -> None:
    """A blob is read without the reader's ETag cache so that no file content outlives its caller (E-67): the memo
    keeps none either, and every read asks GitHub."""
    path = "/repos/o/r/git/blobs/" + "b" * 40
    app = FakeApp({path: {"content": "cG5n"}})
    found = read(app)
    for _ in range(2):
        assert asyncio.run(found.get(path)) == {"content": "cG5n"}
    assert len(app.calls) == 2
    assert found.memo == {}


def test_a_list_is_read_once_within_the_memo() -> None:
    app = FakeApp({"/repos/o/r/pulls/7/files": [{"filename": "a.py"}]})
    found = read(app)
    assert asyncio.run(found.items("/repos/o/r/pulls/7/files")) == [{"filename": "a.py"}]
    assert asyncio.run(found.items("/repos/o/r/pulls/7/files")) == [{"filename": "a.py"}]
    assert len(app.calls) == 1


@dataclass
class PagedApp:
    """GitHub's paged list of a commit's statuses, newest first, that gets a new status while it is read: each call
    answers the list as it is at that moment and lets `step` seconds pass on the clock."""

    clock: Clock
    statuses: list[str]
    step: float
    calls: list[int] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        number = int(params["page"])
        self.calls.append(number)
        size = 2
        page = self.statuses[(number - 1) * size : number * size]
        more = len(self.statuses) > number * size
        self.clock.now += self.step
        return RestAnswer(page, '<x?page=2>; rel="next"' if more else "")


def test_a_list_is_kept_whole_so_its_pages_never_come_from_different_times() -> None:
    """Review 1 of #2076: pages kept apart run out apart. Page 1 read at 0 s and page 2 at 20 s; at 35 s page 1 alone
    would be asked again beside the kept page 2 (`["success:b", "success:a"]` with `["success:guard"]`): the status
    that arrived meanwhile pushes the guard's newest, red status onto a page that is never read, and the guard's older
    green one would win. Kept whole, the list is one answer of one time: within `MEMO_S` of its first page all of it is
    given again, after that all of it is asked again."""
    clock = Clock(0.0)
    app = PagedApp(clock, ["success:a", "failure:guard", "success:guard"], step=20.0)
    found = hubfacts.AppRead(app, clock)  # type: ignore[arg-type]
    statuses = "/repos/o/r/commits/abc/statuses"
    assert asyncio.run(found.items(statuses)) == ["success:a", "failure:guard", "success:guard"]
    assert app.calls == [1, 2]
    assert clock.now == 40.0  # page 1 at 0 s, page 2 at 20 s
    app.statuses.insert(0, "success:b")  # a new status, newest first
    clock.now = 25.0
    assert asyncio.run(found.items(statuses)) == ["success:a", "failure:guard", "success:guard"]  # kept whole
    assert app.calls == [1, 2]
    clock.now = 35.0  # past page 1's time and within page 2's: the whole list is asked again, never page 1 alone
    assert asyncio.run(found.items(statuses)) == ["success:b", "success:a", "failure:guard", "success:guard"]
    assert app.calls == [1, 2, 1, 2]


def test_a_list_that_does_not_read_is_never_kept() -> None:
    app = FakeApp({"/repos/o/r/pulls/7/files": {"not": "a list"}})
    found = read(app)
    for _ in range(2):
        with pytest.raises(GitHubAppError, match="invalid_answer"):
            asyncio.run(found.items("/repos/o/r/pulls/7/files"))
    assert len(app.calls) == 2
    assert found.memo == {}


def _app_of_world() -> FakeApp:
    """The world of the build tests (`test_hubfacts_build.world`) as the App client answers it."""
    answers = world()
    app = FakeApp(dict(answers.answers))
    app.answers[f"/repos/{REPO}/pulls/{NUMBER}"] = pull()
    for path, text in answers.files.items():
        encoded = base64.b64encode(str(text).encode()).decode()
        app.answers[f"/repos/{REPO}/contents/{path}"] = {"content": encoded}
    return app


def test_a_second_build_within_the_memo_asks_github_only_whether_the_head_moved(rules: Rules) -> None:
    """The measurement of the change on the build tests' world: the first build asks every answer once; a second
    build of the same pass (the next build of the repository, or the same pull request again within `MEMO_S`) asks
    only the build's last read of the pull request, which finds a head that moved."""
    app = _app_of_world()
    found = read(app)
    first = asyncio.run(hubfacts.build(found, REPO, NUMBER, protected=(".github/workflows/**",), now=NOW))
    assert first.facts == EXPECTED
    once = found.asked
    assert once == len(set(app.calls)) + 1  # every answer once, and the last read of the pull request
    second = asyncio.run(hubfacts.build(found, REPO, NUMBER, protected=(".github/workflows/**",), now=NOW))
    assert second.facts == EXPECTED
    assert found.asked - once == 1
    assert app.calls[-1] == (f"/repos/{REPO}/pulls/{NUMBER}", ())


def test_the_classes_file_is_read_as_json() -> None:
    """The world's files go through `AppRead.file` as GitHub's contents answer (base64), unchanged."""
    app = _app_of_world()
    text = asyncio.run(read(app).file(REPO, ".github/auto-merge.json", "develop"))
    assert text is not None
    assert json.loads(text)["schema"] == "auto-merge/v1"
