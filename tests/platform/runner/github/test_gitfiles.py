"""U-RUN-github: single files and directories and the paths two commits differ in, over Git's smart HTTP protocol
(`agent_runner.github.gitfiles`, ADR-370 addendum of 2026-12-26), in the form of GitHub's contents API and without a
request GitHub counts; what the objects do not tell as GitHub would is asked over REST (`absent.contents`)."""

from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import TreeEntry
from agent_runner.github import absent, gitdata, gitfiles, gitobj, objects, pull_text
from agent_runner.github.client import GitHubClient

from .test_gitdata import Served

Tree = dict[str, Any]


def tree(served: Served, files: Tree) -> str:
    """The tree of `files`: a dict is a directory, a pair `(mode, text)` a file of that mode, a text a plain one."""
    found = []
    for name, value in files.items():
        if isinstance(value, dict):
            found.append(TreeEntry(name, gitobj.TREE_MODE, tree(served, value)))
        else:
            mode, text = value if isinstance(value, tuple) else (gitobj.FILE_MODE, value)
            found.append(TreeEntry(name, mode, served.store.put_blob(text.encode())))
    return served.store.put_tree(found)


def on(served: Served, files: Tree, *parents: str, branch: str = "main") -> str:
    """A commit of `files`, the tip of `branch`."""
    sha = served.commit(*parents, tree=tree(served, files))
    served.refs[f"refs/heads/{branch}"] = sha
    return sha


FILES: Tree = {
    "README.md": "read\n",
    "run": (gitobj.EXEC_MODE, "go\n"),
    "link": (gitobj.LINK_MODE, "docs"),
    "docs": {"a.md": "a\n", "deep": {"b.md": "b\n"}, "to": (gitobj.LINK_MODE, "a.md")},
}


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_files_and_directories_have_the_form_of_the_contents_api(fmt: str) -> None:
    served = Served(fmt)
    head = on(served, FILES)

    async def main(github: GitHubClient) -> None:
        for ref in (None, "main", head):
            answer = await absent.contents(github, "o/r", "docs/deep/b.md", ref)
            assert answer is not None
            assert (answer.status, answer.data["type"], answer.data["name"]) == (200, "file", "b.md")
            assert answer.data["path"] == "docs/deep/b.md"
            assert base64.b64decode(answer.data["content"]) == b"b\n"
            assert await absent.contents(github, "o/r", "docs/none.md", ref) is None
            assert await absent.contents(github, "o/r", "README.md/none.md", ref) is None
        listed = await gitfiles.contents(github, "o/r", "docs", head)
        assert [(item["name"], item["path"], item["type"]) for item in listed] == [
            ("a.md", "docs/a.md", "file"),
            ("deep", "docs/deep", "dir"),
            ("to", "docs/to", "symlink"),
        ]
        root = await gitfiles.contents(github, "o/r", "", head)
        assert {item["path"]: item["type"] for item in root} == {
            name: {"docs": "dir", "link": "symlink"}.get(name, "file") for name in FILES
        }

    served.ask(main)
    assert served.rest == []


def test_what_did_not_change_is_not_fetched_again() -> None:
    served = Served()
    first = on(served, FILES)

    async def main(github: GitHubClient) -> None:
        await gitfiles.contents(github, "o/r", "docs/deep/b.md", first)
        start = len(served.sent)
        await gitfiles.contents(github, "o/r", "docs/deep/b.md", first)
        assert len(served.sent) == start
        second = on(served, {**FILES, "README.md": "new\n"}, first)
        await gitfiles.contents(github, "o/r", "docs/deep/b.md", second)
        assert len(served.sent) == start + 2  # the commit and its root tree

    served.ask(main)
    assert served.rest == []


def test_the_empty_tree_is_never_fetched() -> None:
    served = Served()
    head = on(served, {})
    assert served.ask(lambda github: gitfiles.contents(github, "o/r", "", head)) == []
    assert len(served.sent) == 1


@pytest.mark.parametrize("path", ["link", "link/a.md", "docs/to", "big"])
def test_what_is_not_in_the_tree_is_asked_over_rest(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitfiles, "CONTENTS_MAX", 10)
    served = Served(rest=lambda _path: httpx.Response(200, json={"type": "file"}))
    on(served, {**FILES, "big": "x" * 11})
    answer = served.ask(lambda github: absent.contents(github, "o/r", path, "main"))
    assert answer is not None
    assert answer.data == {"type": "file"}
    assert served.rest == [f"/repos/o/r/contents/{path}"]


def test_a_missing_ref_or_object_is_asked_over_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served(rest=lambda _path: httpx.Response(200, json=[]))
    head = on(served, FILES)
    root = served.store.commit(head).tree

    async def ask(github: GitHubClient) -> None:
        assert await absent.contents(github, "o/r", "README.md", "main") is not None

    served.ask(lambda github: absent.contents(github, "o/r", "README.md", "gone"))
    assert len(served.rest) == 1
    refusals: list[bytes] = [
        gitpack.error("no"),  # GitHub refuses the tree
        gitpack.answer(gitpack.pack(served.store, [head], gitpack.Limits(1, "tree:0"))),  # it is not in the pack
    ]
    for number, answer in enumerate(refusals):
        served.raw = lambda body, answer=answer: answer if f"want {root}".encode() in body else None  # type: ignore[misc]
        served.ask(ask)
        assert len(served.rest) == number + 2
    served.raw = lambda _body: None
    monkeypatch.setattr(objects, "WANTS_MAX", 0)
    served.ask(ask)
    assert len(served.rest) == 4


BASE: Tree = {"a.md": "1", "src": {"x.py": "1", "y.py": "1"}, "docs": {"g.md": "1"}, "swap": "1"}


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (BASE, []),
        ({**BASE, "a.md": "2"}, ["a.md"]),
        ({**BASE, "a.md": (gitobj.EXEC_MODE, "1")}, ["a.md"]),
        ({**BASE, "src": {"x.py": "1"}}, ["src/y.py"]),
        ({key: value for key, value in BASE.items() if key != "docs"}, ["docs/g.md"]),
        ({**BASE, "docs": {"moved.md": "1"}}, ["docs/g.md", "docs/moved.md"]),  # a renamed file has both paths
        ({**BASE, "new": {"deep": {"n.md": "1"}}}, ["new/deep/n.md"]),
        ({**BASE, "swap": {"in.md": "1"}}, ["swap", "swap/in.md"]),
    ],
)
def test_the_paths_a_branch_changed_since_its_merge_base(head: Tree, expected: list[str]) -> None:
    served = Served()
    base = on(served, BASE)
    on(served, head, base, branch="work")
    on(served, {**BASE, "src": {"x.py": "theirs"}}, base)  # what the base got meanwhile is not the branch's change
    found = served.ask(lambda github: gitfiles.changed(github, "o/r", "main", "work", limit=9))
    assert found == expected
    assert served.rest == []


def test_no_more_directories_are_read_than_the_limit_needs() -> None:
    served = Served()
    base = on(served, BASE)
    on(served, {**BASE, "a.md": "2", "src": {"x.py": "2"}}, base, branch="work")
    assert served.ask(lambda github: gitfiles.changed(github, "o/r", "main", "work", limit=1)) == ["a.md"]


def test_a_tree_that_is_in_many_places_is_not_followed_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seven small trees that name each other ten times are ten million paths."""
    served = Served()
    base = on(served, {"a": "1"})
    nested: Tree = {"leaf": "2"}
    for _ in range(7):
        nested = {"0": nested}
    inner = served.store.put_tree([TreeEntry("leaf", gitobj.FILE_MODE, served.store.put_blob(b"2"))])
    for _ in range(7):
        inner = served.store.put_tree([TreeEntry(f"{n}", gitobj.TREE_MODE, inner) for n in range(10)])
    served.refs["refs/heads/bomb"] = served.commit(base, tree=inner)
    on(served, {"a": "1", **nested}, base, branch="deep")

    def ask(head: str) -> list[str]:
        return served.ask(lambda github: gitfiles.changed(github, "o/r", "main", head, limit=300))

    with pytest.raises(gitdata.Unavailable):
        ask("bomb")
    assert ask("deep") == ["0/0/0/0/0/0/0/leaf"]
    monkeypatch.setattr(gitfiles, "PATH_MAX", 8)
    with pytest.raises(gitdata.Unavailable):
        ask("deep")


def test_a_branch_that_is_not_there_or_shares_no_history_tells_nothing() -> None:
    served = Served()
    on(served, BASE)
    on(served, BASE, branch="work")
    served.refs["refs/heads/other"] = served.commit(tree=tree(served, BASE), message="other")
    for base, head in (("main", "gone"), ("gone", "work"), ("main", "other")):
        with pytest.raises(gitdata.Unavailable):
            served.ask(lambda github, base=base, head=head: gitfiles.changed(github, "o/r", base, head, limit=9))  # type: ignore[misc]


@pytest.mark.parametrize(
    ("head", "docs"),
    [({**BASE, "a.md": "2"}, True), ({**BASE, "a.md": "2", "swap": "2"}, False), (BASE, False)],
    ids=["markdown", "code", "nothing"],
)
def test_a_new_pull_request_of_markdown_files_needs_no_comparison(head: Tree, docs: bool) -> None:
    """Row R-036 (`pull_text.compared`), also for the branch of a fork."""
    served = Served()
    base = on(served, BASE)
    on(served, head, base, branch="work")
    assert served.ask(lambda github: pull_text.compared(github, "o/r", "main", "work")) is docs
    assert served.ask(lambda github: pull_text.compared(github, "o/r", "main", "me:work", fork="me/r")) is docs
    assert served.rest == []


def test_github_compares_a_long_change_an_unnamed_fork_and_what_the_protocol_does_not_tell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served = Served(rest=lambda _path: httpx.Response(200, json={"files": [{"status": "added", "filename": "n.md"}]}))
    base = on(served, BASE)
    on(served, {**BASE, "a.md": "2", "n.md": "2"}, base, branch="work")
    assert served.ask(lambda github: pull_text.compared(github, "o/r", "main", "me:work")) is True
    assert served.ask(lambda github: pull_text.compared(github, "o/r", "main", "gone")) is True
    monkeypatch.setattr(pull_text, "COMPARE_FILES", 2)
    assert served.ask(lambda github: pull_text.compared(github, "o/r", "main", "work")) is True
    assert served.rest == [f"/repos/o/r/compare/main...{head}" for head in ("me:work", "gone", "work")]
