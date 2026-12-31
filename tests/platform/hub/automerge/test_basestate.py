"""U-HUB-automerge base state (ADR-1660 section 4, "The base is taken in"; `agent_hub.automerge.basestate`): what the
hub's pull reader keeps of the base a finished head contains, read with the App (GitHub mocked). Without a database."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import basestate, hubfacts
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
    does not know."""

    def __init__(self, commits: dict[str, dict[str, Any] | None]) -> None:
        self.commits, self.asked = commits, 0

    async def graphql(self, _query: str, variables: dict[str, str]) -> Any:
        self.asked += 1
        found: dict[str, Any] = {
            side: None if self.commits[variables[side]] is None else {"oid": variables[side]} for side in ("old", "new")
        }
        for key, expression in variables.items():
            if ":" in expression:
                commit, _, directory = expression.partition(":")
                found[key] = (self.commits[commit] or {}).get(directory)
        return SimpleNamespace(data={"repository": found})


def _tree(**names: str) -> dict[str, Any]:
    return {"entries": [{"name": name, "mode": 33188, "oid": oid} for name, oid in names.items()]}


def _files(*names: Any) -> list[dict[str, Any]]:
    return [name if isinstance(name, dict) else {"filename": name} for name in names]


CUT = {"files": _files(*map(str, range(300)))}
"""A list of files as long as GitHub gives at most: it may be cut."""


def _state(read: Read, base: str = "develop") -> dict[str, Any] | None:
    return asyncio.run(basestate.state(read, REPO, 7, HEAD, base))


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
    assert found is not None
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
    assert whole is not None
    assert (whole["parents"], whole["by_app"]) == ([OLD, TIP], True)
    assert basestate.bare_commit({"sha": HEAD})["parents"] is None


def test_a_head_that_contains_the_tip_asks_for_no_files_of_the_base() -> None:
    read = Read(_files("a.py"), None, **{OURS: {"merge_base_commit": {"sha": TIP}}})
    found = _state(read)
    assert found is not None
    assert (found["merge_base"], found["common"], found["total"]) == (TIP, [], 0)
    assert THEIRS not in read.paths


def test_at_most_the_kept_paths_and_the_count_of_all() -> None:
    names = [f"f{index:03}" for index in range(basestate.PATHS + 1)]
    trees = Trees({OLD: {"": _tree(**dict.fromkeys(names, "1"))}, TIP: {"": _tree(**dict.fromkeys(names, "2"))}})
    read = Read(_files(*names), {"files": _files(*names)})
    read.app = trees
    found = _state(read)
    assert found is not None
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
    assert found is not None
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


@pytest.mark.parametrize(
    "commits",
    [{OLD: None, TIP: {}}, {OLD: {"": []}, TIP: {}}, {OLD: {"": {"entries": "none"}}, TIP: {}}],
    ids=["unknown commit", "no tree", "no list"],
)
def test_directories_out_of_form_are_unread(commits: dict[str, Any]) -> None:
    read = Read(_files("a.py"), CUT)
    read.app = Trees(commits)
    assert _state(read) == {"unread": True}


def test_the_rate_limit_is_raised() -> None:
    with pytest.raises(GitHubAppError, match="rate_limited"):
        _state(Read(_files("a.py"), GitHubAppError("rate_limited", 403)))


def test_only_the_named_authors_and_no_release_base() -> None:
    read = Read(_files("a.py"), {"files": []}, **{PULL: {"user": {"login": "dev-one"}, "changed_files": 1}})
    assert _state(read) is None
    assert read.paths == [PULL]
    assert _state(Read(_files("a.py"), {"files": []}), "main") is None
    assert basestate.covers("DFX-agent[bot]", "develop")
    assert not basestate.covers("dfx-agent", "staging")


def test_an_account_is_named_by_its_digest_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not basestate.covers("Synthetic-Account", "develop")
    [account] = [each for each in basestate.AUTHORS if "agent" not in each]
    assert not basestate.covers(account, "main")
    monkeypatch.setattr(basestate, "AUTHORS", {"50a5ee17cb005388e7f31e1ed28043dda745bb3d2b65d8042afaead6fd4af575"})
    assert basestate.covers("Synthetic-Account", "develop")
    assert not basestate.covers("Synthetic-Account", "staging")


def test_the_build_keeps_the_state_beside_auto_merge_s_facts() -> None:
    built = hubfacts.Built(HEAD, "develop", {"checks": "success"}, hubfacts.Checked(True))
    kept = asyncio.run(basestate.with_state(Read(_files("a.py"), {"files": _files("a.py")}), REPO, 7, built))
    assert kept.facts["checks"] == "success"
    assert kept.facts[basestate.KEY]["common"] == ["a.py"]
    assert not basestate.unread(kept.facts)
    unread = asyncio.run(basestate.with_state(Read(_files("a.py"), CUT), REPO, 7, built))
    assert basestate.unread(unread.facts)
    other = Read(_files("a.py"), None, **{PULL: {"user": None}})
    assert asyncio.run(basestate.with_state(other, REPO, 7, built)) is built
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
    ours = basestate.known({**STATE, "by_app": True})
    assert ours is not None
    assert ours.by_app
    wrong: list[Any] = [None, [], {"unread": True}, {}]
    wrong += [{**STATE, "tip": None}, {**STATE, "merge_base": 7}, {**STATE, "total": True}, {**STATE, "total": 0}]
    wrong += [{**STATE, "common": "a.py"}, {**STATE, "parents": [7]}, {**STATE, "paths": "a.py"}]
    wrong += [{**STATE, "common": []}, {**STATE, "common": None}, {**STATE, "parents": None}]
    for each in wrong:
        assert basestate.known(each) is None, each
