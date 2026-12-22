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
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.pulls.github_app import GitHubAppError, RestAnswer
from tests.platform.hub.automerge.test_hubfacts_build import EXPECTED, NOW, NUMBER, REPO, Rules, pull, rules, world

__all__ = ["rules"]


@dataclass
class Clock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now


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


def test_the_pages_of_a_list_are_kept_each() -> None:
    app = FakeApp({"/repos/o/r/pulls/7/files": [{"filename": "a.py"}]})
    found = read(app)
    assert asyncio.run(found.items("/repos/o/r/pulls/7/files")) == [{"filename": "a.py"}]
    assert asyncio.run(found.items("/repos/o/r/pulls/7/files")) == [{"filename": "a.py"}]
    assert len(app.calls) == 1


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
