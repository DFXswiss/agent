"""U-HUB-automerge base state (ADR-1660 section 4, "The base is taken in"; `agent_hub.automerge.basestate`): what the
hub's pull reader keeps of the base a finished head contains, read with the App (GitHub mocked). Without a database."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import basestate, hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import identity
from agent_hub.pulls.github_app import GitHubAppError

REPO = "invented-org/invented-core"
HEAD, TIP, OLD = "c" * 40, "d" * 40, "e" * 40
PULL = f"/repos/{REPO}/pulls/7"
REF = f"/repos/{REPO}/git/ref/heads/develop"
OURS = f"/repos/{REPO}/compare/{TIP}...{HEAD}"
THEIRS = f"/repos/{REPO}/compare/{OLD}...{TIP}"
COMMIT = f"/repos/{REPO}/git/commits/{HEAD}"


class Read:
    """GitHub's answers by path (an exception is raised), and with `trees` the directories of two commits."""

    def __init__(self, files: list[dict[str, Any]], theirs: Any, **answers: Any) -> None:
        self.files = files
        self.answers: dict[str, Any] = {
            PULL: {"user": {"login": "dfx-agent[bot]"}, "changed_files": len(files)},
            REF: {"object": {"sha": TIP}},
            OURS: {"merge_base_commit": {"sha": OLD}},
            THEIRS: theirs,
            COMMIT: {"sha": HEAD, "parents": [{"sha": OLD}], "verification": {"verified": True}},
            **answers,
        }
        self.paths: list[str] = []
        self.app: Any = None

    async def get(self, path: str, _params: Any = None) -> Any:
        self.paths.append(path)
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return found

    async def items(self, path: str, *, max_pages: int) -> list[dict[str, Any]]:
        assert path == f"{PULL}/files"
        assert max_pages > 1
        return self.files


class Trees:
    """The GraphQL answers of `basestate._changed`: per commit the entries of its directories, None for a commit GitHub
    does not know; without the field `missing`, and with the errors `issues` GitHub reported beside its data."""

    def __init__(
        self, commits: dict[str, dict[str, Any] | None], *, missing: str = "", issues: tuple[Any, ...] = ()
    ) -> None:
        self.commits, self.asked, self.missing, self.issues = commits, 0, missing, issues

    async def graphql(self, query: str, variables: dict[str, str]) -> Any:
        assert "rateLimit { remaining resetAt }" in query  # `GitHubApp.graphql` sends no query without it
        self.asked += 1
        found: dict[str, Any] = {
            side: None if self.commits[variables[side]] is None else {"oid": variables[side]} for side in ("old", "new")
        }
        for key, expression in variables.items():
            if ":" in expression:
                commit, _, directory = expression.partition(":")
                found[key] = (self.commits[commit] or {}).get(directory)
        found.pop(self.missing, None)
        return SimpleNamespace(data={"repository": found}, issues=self.issues)


def _tree(**names: str) -> dict[str, Any]:
    return {"entries": [{"name": name, "mode": 33188, "oid": oid} for name, oid in names.items()]}


def _files(*names: Any) -> list[dict[str, Any]]:
    return [name if isinstance(name, dict) else {"filename": name, "status": "added"} for name in names]


CUT = {"files": _files(*map(str, range(300)))}
"""A list of files as long as GitHub gives at most: it may be cut."""


def _state(read: Read) -> dict[str, Any]:
    return asyncio.run(basestate.state(read, REPO, 7, HEAD, "develop"))


def test_the_files_both_sides_changed_with_old_paths_and_removed_files() -> None:
    renamed = {"filename": "new.py", "previous_filename": "old.py"}
    ours = _files("a.py", renamed, {"filename": "gone", "status": "removed"})
    theirs = {"files": _files("old.py", "gone", "other.md")}
    assert _state(Read(ours, theirs)) == {
        "tip": TIP,
        "merge_base": OLD,
        "common": ["gone", "old.py"],
        "total": 2,
        "paths": ["a.py", "gone", "new.py", "old.py"],
        "parents": [OLD],
        "verified": True,
        "by_app": False,
    }


OF_APP = f"4242+{identity.load().slug}[bot]@users.noreply.github.com"
"""The author's address of a commit GitHub makes for the platform's App."""


@pytest.mark.parametrize(
    ("author", "by_app"),
    [
        ({"email": OF_APP}, True),
        ({"email": f"x{OF_APP}"}, False),
        ({"email": OF_APP.replace("[bot]", "")}, False),
        ({"email": "4242+other[bot]@users.noreply.github.com"}, False),
        ({"email": None}, False),
        ({}, False),
        (None, False),
    ],
)
def test_whether_the_platform_s_app_made_the_commit(author: Any, by_app: bool) -> None:
    commit = {"sha": HEAD, "parents": [{"sha": OLD}], "verification": {"verified": True}, "author": author}
    found = _state(Read(_files("a.py"), {"files": []}, **{COMMIT: commit}))
    assert (found["by_app"], found["verified"]) == (by_app, True)


@pytest.mark.parametrize("reason", sorted(basestate.UNCHECKED))
def test_a_signature_github_could_not_check_yet_is_unread(reason: str) -> None:
    commit = {"sha": HEAD, "parents": [{"sha": OLD}], "verification": {"verified": False, "reason": reason}}
    assert _state(Read(_files("a.py"), {"files": []}, **{COMMIT: commit})) == {"unread": True}
    assert basestate.unsettled(basestate.bare_commit(commit))


def test_what_a_build_keeps_of_a_commit_says_the_same_state() -> None:
    """The kept answer names no message, person or signature, and the state read from it is the one of the whole."""
    commit = {
        "sha": HEAD,
        "message": "a text",
        "author": {"name": "a person", "email": OF_APP, "date": "2026-12-31T00:00:00Z"},
        "parents": [{"sha": OLD, "url": "u"}, {"sha": TIP, "url": "u"}],
        "verification": {"verified": True, "reason": "valid", "signature": "s", "payload": "p"},
    }
    bare = basestate.bare_commit(commit)
    assert bare == {
        "sha": HEAD,
        "parents": [{"sha": OLD}, {"sha": TIP}],
        "author": {"email": OF_APP},
        "verification": {"verified": True, "reason": "valid"},
    }
    whole, kept = (_state(Read(_files("a.py"), {"files": []}, **{COMMIT: each})) for each in (commit, bare))
    assert whole == kept
    assert (whole["parents"], whole["by_app"]) == ([OLD, TIP], True)
    assert basestate.bare_commit({"sha": HEAD})["parents"] is None


def test_a_head_that_contains_the_tip_asks_for_no_files_of_the_base() -> None:
    read = Read(_files("a.py"), None, **{OURS: {"merge_base_commit": {"sha": TIP}}})
    found = _state(read)
    assert (found["merge_base"], found["common"], found["total"]) == (TIP, [], 0)
    assert THEIRS not in read.paths


def test_at_most_the_kept_paths_and_the_count_of_all() -> None:
    names = [f"f{index:03}" for index in range(basestate.PATHS + 1)]
    trees = Trees({OLD: {"": _tree(**dict.fromkeys(names, "1"))}, TIP: {"": _tree(**dict.fromkeys(names, "2"))}})
    read = Read(_files(*names), {"files": _files(*names)})
    read.app = trees
    found = _state(read)
    assert (len(found["common"]), found["total"], found["paths"]) == (basestate.KEPT, len(names), None)


def test_a_list_github_may_have_cut_is_replaced_by_the_directories() -> None:
    """A changed content, a removed and an added file, a directory only one side has, and one unchanged file; more
    directories than one request asks for."""
    many = [f"d{index}/same" for index in range(basestate.DIRECTORIES)]
    read = Read(_files("a/changed", "a/gone", "a/added", "a/same", "fresh/x", *many), CUT)
    same = {f"d{index}": _tree(same="1") for index in range(basestate.DIRECTORIES)}
    old = {**same, "a": _tree(changed="1", gone="1", same="1")}
    new = {**same, "a": _tree(changed="2", added="1", same="1"), "fresh": _tree(x="1")}
    read.app = Trees({OLD: old, TIP: new})
    found = _state(read)
    assert found["common"] == ["a/added", "a/changed", "a/gone", "fresh/x"]
    assert read.app.asked == 2


@pytest.mark.parametrize(
    ("theirs", "answers"),
    [
        (CUT, {}),
        ({"files": []}, {PULL: []}),
        ({"files": []}, {PULL: {"user": {"login": "dfx-agent[bot]"}, "changed_files": 9}}),
        ({"files": []}, {REF: GitHubAppError("not_found", 404)}),
        ({"files": []}, {OURS: {}}),
        ({"files": []}, {OURS: {"merge_base_commit": {}}}),
        ({"files": []}, {COMMIT: {"sha": OLD, "parents": []}}),
        ({"files": []}, {COMMIT: {"sha": HEAD, "parents": None}}),
        (GitHubAppError("unavailable", 502), {}),
    ],
    ids=["cut", "pull", "own list", "tip", "compare", "merge base", "commit", "parents", "no answer"],
)
def test_what_does_not_read_is_unread_and_never_guessed(theirs: Any, answers: dict[str, Any]) -> None:
    assert _state(Read(_files("a.py"), theirs, **answers)) == {"unread": True}


NO_ENTRIES: tuple[Any, ...] = ([], {}, {"entries": None}, {"entries": "none"})


@pytest.mark.parametrize(
    "commits",
    [
        {OLD: None, TIP: {}},
        *({OLD: {"": tree}, TIP: {"": tree}} for tree in NO_ENTRIES),
        *(
            {OLD: {"": {"entries": [entry]}}, TIP: {"": {"entries": [entry]}}}
            for entry in (
                "a.py",
                {"mode": 33188, "oid": "1"},
                {"name": "a.py", "oid": "1"},
                {"name": "a.py", "mode": "33188", "oid": "1"},
                {"name": "a.py", "mode": 33188},
                {"name": "a.py", "mode": 33188, "oid": None},
            )
        ),
    ],
    ids=[
        *("unknown commit", "no tree", "a file now", "null entries", "no list"),
        *("no entry", "no name", "no mode", "a mode in text", "no object", "null object"),
    ],
)
def test_directories_out_of_form_are_unread(commits: dict[str, Any]) -> None:
    """The same defect on both sides is no equal directory: it says nothing."""
    read = Read(_files("a.py"), CUT)
    read.app = Trees(commits)
    assert _state(read) == {"unread": True}


RENAMED = {"filename": "new.py", "status": "renamed"}


@pytest.mark.parametrize("status", [{}, {"status": None}, {"status": ""}])
def test_an_entry_without_a_status_may_be_a_rename(status: dict[str, Any]) -> None:
    """In the list of either side: without its old path it is unread, and with it the path counts."""
    entry = {"filename": "new.py", **status}
    assert _state(Read([entry], {"files": _files("other.py")})) == {"unread": True}
    assert _state(Read(_files("old.py"), {"files": [entry]})) == {"unread": True}
    named = {**entry, "previous_filename": "old.py"}
    assert _state(Read([named], {"files": _files("old.py")}))["common"] == ["old.py"]
    assert _state(Read(_files("old.py"), {"files": [named]}))["common"] == ["old.py"]


@pytest.mark.parametrize("old", [{}, {"previous_filename": None}, {"previous_filename": ""}])
def test_a_rename_without_its_old_path_is_unread(old: dict[str, Any]) -> None:
    """In the list of either side: the other side may have changed exactly the path that is not named."""
    renamed = {**RENAMED, **old}
    assert _state(Read([renamed], {"files": _files("old.py")})) == {"unread": True}
    theirs = Read(_files("old.py"), {"files": [renamed]})
    theirs.app = Trees({OLD: {"": _tree()}, TIP: {"": _tree()}})
    assert _state(theirs) == {"unread": True}


@pytest.mark.parametrize(
    "changed",
    [
        {"filename": "src/a.py", "status": "modified"},
        {"filename": "src/a.py", "status": "changed"},
        {"filename": "src/a.py", "status": "removed"},
        {"filename": "src/b.py", "status": "renamed", "previous_filename": "src/a.py"},
    ],
    ids=["modified", "changed", "removed", "renamed"],
)
@pytest.mark.parametrize("missing", ["the directory", "the entry"])
def test_a_directory_without_a_file_the_pull_request_found_is_unread(changed: dict[str, str], missing: str) -> None:
    """The merge base has the file for certain, so an answer without it on both sides is no unchanged file."""
    sides: dict[str, Any] = {} if missing == "the directory" else {"src": _tree(other="1")}
    read = Read([changed], CUT)
    read.app = Trees({OLD: sides, TIP: sides})
    assert _state(read) == {"unread": True}
    read.app = Trees({OLD: {"src": _tree(**{"a.py": "1"})}, TIP: sides})
    assert _state(read)["common"] == ["src/a.py"]


@pytest.mark.parametrize("missing", ["a0", "b0", "old", "new"])
def test_a_field_github_left_out_is_unread(missing: str) -> None:
    read = Read(_files("a.py"), CUT)
    read.app = Trees({OLD: {}, TIP: {}}, missing=missing)
    assert _state(read) == {"unread": True}


def test_a_directory_no_side_has_is_an_answer_and_one_github_failed_at_is_none() -> None:
    """GitHub says null for both; only its errors beside the data tell them apart. The pull request adds the file, so
    neither commit has it."""
    read = Read(_files({"filename": "gone/a.py", "status": "added"}), CUT)
    read.app = Trees({OLD: {}, TIP: {}})
    assert _state(read)["common"] == []
    read.app = Trees({OLD: {}, TIP: {}}, issues=("a field timed out",))
    assert _state(read) == {"unread": True}


def test_the_rate_limit_is_raised() -> None:
    with pytest.raises(GitHubAppError, match="rate_limited"):
        _state(Read(_files("a.py"), GitHubAppError("rate_limited", 403)))


def test_the_build_keeps_the_state_beside_auto_merge_s_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whom the rule reaches is a read of the hub's own rows (`COVERED`, `merging/test_basetake.py`); for every other
    pull request GitHub is not asked."""
    reached = [True]
    monkeypatch.setattr(basestate, "covered", lambda _connection, _repo, number: number == 7 and reached[0])
    context: Any = SimpleNamespace(pool=SimpleNamespace(connection=contextlib.nullcontext))
    pull = SimpleNamespace(repo_id=uuid7(), full_name=REPO, number=7)
    built = hubfacts.Built(HEAD, "develop", {"checks": "success"}, hubfacts.Checked(True))

    def with_state(read: Read) -> hubfacts.Built:
        return asyncio.run(basestate.with_state(context, read, pull, built))

    kept = with_state(Read(_files("a.py"), {"files": _files("a.py")}))
    assert kept.facts["checks"] == "success"
    assert kept.facts[basestate.KEY]["common"] == ["a.py"]
    assert not basestate.unread(kept.facts)
    assert basestate.unread(with_state(Read(_files("a.py"), CUT)).facts)
    reached[0] = False
    other = Read(_files("a.py"), None)
    assert with_state(other) is built
    assert other.paths == []
    assert basestate.KEY in hubfacts.UNKEYED  # a base that moves orders nothing again by itself


STATE = {
    "tip": TIP,
    "merge_base": OLD,
    "common": ["a.py"],
    "total": 1,
    "paths": ["a.py", "b.py"],
    "parents": [OLD],
    "verified": True,
}


def test_the_executor_takes_only_a_state_in_form() -> None:
    assert basestate.known(STATE) == basestate.Known(
        TIP, OLD, ("a.py",), 1, frozenset({"a.py", "b.py"}), (OLD,), verified=True
    )
    many = basestate.known({**STATE, "paths": None, "verified": None})
    assert many is not None
    assert (many.paths, many.verified, many.by_app) == (None, False, False)
    for merge_base, common, behind in ((OLD, ["a.py"], True), (OLD, [], True), (TIP, [], False)):
        found = basestate.known({**STATE, "merge_base": merge_base, "common": common, "total": len(common)})
        assert found is not None
        assert found.behind is behind  # whatever files the base changed
    ours = basestate.known({**STATE, "by_app": True})
    assert ours is not None
    assert ours.by_app
    wrong: list[Any] = [None, [], {"unread": True}, {}]
    wrong += [{**STATE, "tip": None}, {**STATE, "merge_base": 7}, {**STATE, "total": True}, {**STATE, "total": 0}]
    wrong += [{**STATE, "common": "a.py"}, {**STATE, "parents": [7]}, {**STATE, "paths": "a.py"}]
    wrong += [{**STATE, "common": []}, {**STATE, "common": None}, {**STATE, "parents": None}]
    for each in wrong:
        assert basestate.known(each) is None, each
